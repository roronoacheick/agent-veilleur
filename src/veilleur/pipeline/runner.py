"""Orchestration d'un run complet du veilleur.

collecte → normalisation → dédoublonnage → pré-filtrage → classification/scoring
→ construction validée → écriture idempotente via l'API.

Chaque étape compte ce qui entre, ce qui sort et pourquoi elle rejette : ces
compteurs alimentent les logs de confiance et le panneau « Coût » du dashboard.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from veilleur.api_client import ApiClient, ApiError
from veilleur.collectors import CollectContext, CollectorRegistry
from veilleur.config.pipeline import PipelineConfig
from veilleur.config.sources import SourcesFile
from veilleur.domain.articles import Article, Candidate, Rejection
from veilleur.domain.keys import idempotency_key
from veilleur.domain.models import (
    OpportunityCreate,
    QuestionCreate,
    QuestionReason,
    ScoreBreakdown,
    SourceRef,
)
from veilleur.pipeline.dedup import deduplicate
from veilleur.pipeline.normalize import normalize
from veilleur.pipeline.prefilter import EntityMatcher
from veilleur.pipeline.scoring import Classification, Classifier, HeuristicScorer
from veilleur.pipeline.text import truncate


@dataclass(slots=True)
class ScoredCandidate:
    candidate: Candidate
    classification: Classification
    score: ScoreBreakdown
    opportunity: OpportunityCreate | None = None
    write_status: str = "pending"  # pending | created | duplicate | dry_run | error


@dataclass(slots=True)
class RunReport:
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    dry_run: bool = False
    funnel: dict[str, int] = field(default_factory=dict)
    rejections: Counter[str] = field(default_factory=Counter)
    denied_sources: list[tuple[str, str, str]] = field(default_factory=list)  # id, url, raison
    errors: list[str] = field(default_factory=list)
    questions: list[QuestionCreate] = field(default_factory=list)
    results: list[ScoredCandidate] = field(default_factory=list)

    @property
    def created(self) -> int:
        return sum(r.write_status == "created" for r in self.results)

    @property
    def duplicates(self) -> int:
        return sum(r.write_status == "duplicate" for r in self.results)


class Pipeline:
    def __init__(
        self,
        api: ApiClient,
        sources: SourcesFile,
        config: PipelineConfig,
        collectors: CollectorRegistry,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._api = api
        self._sources = sources
        self._config = config
        self._collectors = collectors
        self._clock = clock
        self._classifier = Classifier(config.classification)
        self._scorer = HeuristicScorer(config.scoring)

    def run_once(self, *, dry_run: bool = False) -> RunReport:
        now = self._clock()
        report = RunReport(run_id=uuid.uuid4().hex[:12], started_at=now, dry_run=dry_run)

        themes = self._api.list_themes()
        entities = {t.id: self._api.list_entities(t.id) for t in themes}
        ctx = CollectContext(themes=themes, entities_by_theme=entities, now=now)
        self._ask_about_uncovered_themes(ctx, report, now)

        # 1. Collecte : chaque source une seule fois, si elle couvre une thématique active.
        raw_items = []
        for source in self._sources.sources:
            if not source.enabled or not ctx.themes_for(source):
                continue
            collector = self._collectors.get(source.kind)
            if collector is None:
                report.errors.append(f"aucun collector pour le type '{source.kind}' ({source.id})")
                continue
            result = collector.collect(source, ctx)
            raw_items.extend(result.items)
            report.denied_sources.extend((source.id, u, r) for u, r in result.denied)
            report.errors.extend(result.errors)
        report.funnel["collected"] = len(raw_items)

        # 2. Normalisation
        articles: list[Article] = []
        for item in raw_items:
            normalized = normalize(item, self._config.normalization, now)
            if isinstance(normalized, Rejection):
                report.rejections[f"{normalized.stage}: {normalized.reason}"] += 1
            else:
                articles.append(normalized)
        report.funnel["normalized"] = len(articles)

        # 3. Dédoublonnage
        clusters = deduplicate(articles, self._config.dedup.title_similarity)
        report.funnel["unique"] = len(clusters)

        # 4. Pré-filtrage par entités suivies
        matcher = EntityMatcher(themes, entities)
        candidates = []
        for cluster in clusters:
            candidate = matcher.to_candidate(cluster, self._config.prefilter.min_entity_matches)
            if candidate is None:
                report.rejections["prefilter: aucune entité suivie citée"] += 1
            else:
                candidates.append(candidate)
        report.funnel["candidates"] = len(candidates)

        # 5. Classification + scoring
        scored = []
        for candidate in candidates:
            classification = self._classifier.classify(candidate)
            score = self._scorer.score(candidate, classification, now)
            if score.total < self._config.scoring.min_total:
                report.rejections["scoring: score total sous le seuil"] += 1
                continue
            scored.append(ScoredCandidate(candidate, classification, score))
        scored.sort(key=lambda s: s.score.total, reverse=True)
        report.funnel["scored"] = len(scored)

        # 6. Construction validée + écriture idempotente
        for item in scored:
            try:
                item.opportunity = build_opportunity(item, now)
            except ValidationError as exc:
                item.write_status = "error"
                report.errors.append(f"opportunité invalide non envoyée : {exc.errors()[0]}")
                continue
            if dry_run:
                item.write_status = "dry_run"
                continue
            try:
                item.write_status = self._api.create_opportunity(item.opportunity).status
            except ApiError as exc:
                item.write_status = "error"
                report.errors.append(f"écriture refusée : {exc}")
        report.results = scored
        report.funnel["written"] = report.created

        if not dry_run:
            for question in report.questions:
                try:
                    self._api.create_question(question)
                except ApiError as exc:
                    report.errors.append(f"question non enregistrée : {exc}")

        report.finished_at = self._clock()
        return report

    def _ask_about_uncovered_themes(
        self, ctx: CollectContext, report: RunReport, now: datetime
    ) -> None:
        """Règle 4 : thématique active sans source → on le signale au lieu d'ignorer."""
        for theme in ctx.themes:
            if self._sources.enabled_for(theme.slug):
                continue
            week = now.strftime("%G-W%V")
            report.questions.append(
                QuestionCreate(
                    idempotency_key=idempotency_key("uncovered-theme", theme.slug, week),
                    theme_id=theme.id,
                    reason=QuestionReason.MISSING_INFO,
                    question=(
                        f"Aucune source autorisée ne couvre la thématique « {theme.name} » : "
                        "quels flux ajouter dans config/sources.yaml ?"
                    ),
                    context="La thématique est active en base mais aucune source ne la couvre.",
                    created_at=now,
                )
            )


def build_opportunity(item: ScoredCandidate, now: datetime) -> OpportunityCreate:
    """Assemble une opportunité ; la validation Pydantic garantit le format attendu."""
    candidate = item.candidate
    rep = candidate.cluster.representative
    articles = sorted(candidate.cluster.articles, key=lambda a: (-a.reliability, a.published_at))
    summary = rep.excerpt if len(rep.excerpt) >= 20 else f"{rep.title} — {rep.publisher}"
    reason = item.classification.sensitive_reason
    return OpportunityCreate(
        idempotency_key=idempotency_key(candidate.theme.slug, rep.canonical_url),
        theme_id=candidate.theme.id,
        type=item.classification.type,
        title=truncate(rep.title, 200),
        summary=truncate(summary, 1000),
        entity_ids=sorted({e.id for e in candidate.entities}),
        event_date=None,  # jamais devinée : viendra des sources structurées (étape 5)
        sources=[
            SourceRef(
                url=a.url,
                title=truncate(a.title, 300),
                publisher=truncate(a.publisher, 120),
                published_at=a.published_at,
                reliability=a.reliability,
            )
            for a in articles[:20]
        ],
        score=item.score,
        sensitive=reason is not None,
        sensitive_reason=truncate(reason, 300) if reason else None,
        detected_at=now,
    )
