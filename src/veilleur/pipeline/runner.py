"""Orchestration d'un run complet du veilleur.

collecte → quarantaine de sécurité → normalisation → dédoublonnage → pré-filtrage
→ score heuristique → évaluation LLM (cache, lots, budget) → construction validée
→ écriture idempotente via l'API.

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
from veilleur.domain.articles import Article, Candidate, RawItem, Rejection
from veilleur.domain.keys import idempotency_key
from veilleur.domain.models import (
    OpportunityCreate,
    OpportunityType,
    QuestionCreate,
    QuestionReason,
    ScoreBreakdown,
    SourceRef,
)
from veilleur.llm import Assessment, LlmItem, LlmScorer, LlmStats, cache_key
from veilleur.llm.prompts import estimate_tokens
from veilleur.pipeline.dedup import deduplicate
from veilleur.pipeline.normalize import normalize
from veilleur.pipeline.prefilter import EntityMatcher
from veilleur.pipeline.scoring import Classification, Classifier, HeuristicScorer
from veilleur.security import InjectionDetector
from veilleur.text import truncate


@dataclass(frozen=True, slots=True)
class SecurityEvent:
    stage: str  # collect | llm
    source_id: str
    url: str
    title: str
    score: int
    signals: str


@dataclass(slots=True)
class ScoredCandidate:
    candidate: Candidate
    classification: Classification
    score: ScoreBreakdown
    assessment: Assessment | None = None
    scored_by: str = "heuristic"  # heuristic | llm | llm_cache
    opportunity: OpportunityCreate | None = None
    write_status: str = "pending"  # pending | created | duplicate | dry_run | error

    @property
    def type(self) -> OpportunityType:
        return self.assessment.type if self.assessment else self.classification.type

    @property
    def sensitive_reason(self) -> str | None:
        """Union heuristique + LLM : le modèle peut ajouter un signalement, jamais en retirer."""
        reasons = (
            [self.classification.sensitive_reason] if self.classification.sensitive_reason else []
        )
        if self.assessment and self.assessment.sensitive and self.assessment.sensitive_reason:
            reasons.append(f"selon l'analyse : {self.assessment.sensitive_reason}")
        return "; ".join(reasons) or None


@dataclass(slots=True)
class RunReport:
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    dry_run: bool = False
    funnel: dict[str, int] = field(default_factory=dict)
    rejections: Counter[str] = field(default_factory=Counter)
    denied_sources: list[tuple[str, str, str]] = field(default_factory=list)  # id, url, raison
    security_events: list[SecurityEvent] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    questions: list[QuestionCreate] = field(default_factory=list)
    results: list[ScoredCandidate] = field(default_factory=list)
    llm: LlmStats | None = None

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
        detector: InjectionDetector | None = None,
        llm: LlmScorer | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._api = api
        self._sources = sources
        self._config = config
        self._collectors = collectors
        self._detector = detector
        self._llm = llm
        self._clock = clock
        self._classifier = Classifier(config.classification)
        self._scorer = HeuristicScorer(config.scoring)

    def run_once(self, *, dry_run: bool = False) -> RunReport:
        now = self._clock()
        report = RunReport(run_id=uuid.uuid4().hex[:12], started_at=now, dry_run=dry_run)
        if self._llm is not None:
            report.llm = self._llm.new_stats()

        themes = self._api.list_themes()
        entities = {t.id: self._api.list_entities(t.id) for t in themes}
        ctx = CollectContext(themes=themes, entities_by_theme=entities, now=now)
        self._ask_about_uncovered_themes(ctx, report, now)

        raw_items = self._collect(ctx, report)
        safe_items = self._quarantine(raw_items, report)

        # Normalisation
        articles: list[Article] = []
        for item in safe_items:
            normalized = normalize(item, self._config.normalization, now)
            if isinstance(normalized, Rejection):
                report.rejections[f"{normalized.stage}: {normalized.reason}"] += 1
            else:
                articles.append(normalized)
        report.funnel["normalized"] = len(articles)

        # Dédoublonnage
        clusters = deduplicate(articles, self._config.dedup.title_similarity)
        report.funnel["unique"] = len(clusters)

        # Pré-filtrage par entités suivies
        matcher = EntityMatcher(themes, entities)
        candidates = []
        for cluster in clusters:
            candidate = matcher.to_candidate(cluster, self._config.prefilter.min_entity_matches)
            if candidate is None:
                report.rejections["prefilter: aucune entité suivie citée"] += 1
            else:
                candidates.append(candidate)
        report.funnel["candidates"] = len(candidates)

        # Score heuristique (classement avant LLM)
        scored = []
        for candidate in candidates:
            classification = self._classifier.classify(candidate)
            score = self._scorer.score(candidate, classification, now)
            if score.total < self._config.scoring.min_total:
                report.rejections["scoring: score heuristique sous le seuil"] += 1
                continue
            scored.append(ScoredCandidate(candidate, classification, score))
        scored.sort(key=lambda s: s.score.total, reverse=True)
        report.funnel["scored"] = len(scored)

        # Évaluation LLM des meilleurs candidats seulement
        validated = self._assess_with_llm(scored, report, now) if self._llm else scored
        validated.sort(key=lambda s: s.score.total, reverse=True)
        report.funnel["validated"] = len(validated)

        self._write(validated, report, now, dry_run)
        report.finished_at = self._clock()
        return report

    # ─── Étapes ──────────────────────────────────────────────────

    def _collect(self, ctx: CollectContext, report: RunReport) -> list[RawItem]:
        """Chaque source une seule fois, si elle couvre une thématique active."""
        raw_items: list[RawItem] = []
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
        if report.llm is not None and self._llm is not None:
            system = self._llm.system_tokens
            report.llm.naive_input_tokens = sum(
                system + estimate_tokens(f"{i.title} {i.summary}") for i in raw_items
            )
        return raw_items

    def _quarantine(self, raw_items: list[RawItem], report: RunReport) -> list[RawItem]:
        """Règle 5 : un article qui tente de manipuler un LLM n'ira jamais plus loin."""
        if self._detector is None:
            report.funnel["safe"] = len(raw_items)
            return raw_items
        safe = []
        for item in raw_items:
            # Texte brut, HTML caché compris (commentaires, balises masquées).
            inspection = self._detector.inspect(item.title, item.summary, *item.categories)
            if inspection.suspicious:
                report.rejections["security: injection suspectée (quarantaine)"] += 1
                report.security_events.append(
                    SecurityEvent(
                        "collect",
                        item.source_id,
                        item.url,
                        truncate(item.title, 120),
                        inspection.score,
                        inspection.summary,
                    )
                )
            else:
                safe.append(item)
        report.funnel["safe"] = len(safe)
        return safe

    def _assess_with_llm(
        self, scored: list[ScoredCandidate], report: RunReport, now: datetime
    ) -> list[ScoredCandidate]:
        assert self._llm is not None
        assert report.llm is not None
        cfg = self._llm.config
        selected = scored[: cfg.max_candidates_per_run]
        for _ in scored[cfg.max_candidates_per_run :]:
            report.rejections["llm: reporté au prochain run (quota par run)"] += 1
        report.llm.deferred = len(scored) - len(selected)

        items = {id(s): self._llm_item(s, cfg.max_excerpt_chars) for s in selected}
        results, from_cache = self._llm.assess(list(items.values()), now, report.llm)

        validated: list[ScoredCandidate] = []
        for s in selected:
            item = items[id(s)]
            assessment = results.get(item.cache_key)
            if assessment is None:
                s.scored_by = "heuristic"  # repli explicite : échec, budget ou sortie invalide
                validated.append(s)
                continue
            s.assessment = assessment
            s.scored_by = "llm_cache" if item.cache_key in from_cache else "llm"
            rep = s.candidate.cluster.representative
            if assessment.manipulation_suspected:
                report.rejections["security: manipulation signalée par le modèle"] += 1
                report.security_events.append(
                    SecurityEvent(
                        "llm",
                        rep.source_id,
                        rep.url,
                        truncate(rep.title, 120),
                        0,
                        "le modèle a détecté une tentative de manipulation",
                    )
                )
                continue
            if assessment.needs_human and assessment.question:
                report.rejections["llm: information à clarifier (question posée)"] += 1
                report.questions.append(self._question_from(s, assessment, now))
                continue
            if not assessment.is_opportunity:
                report.rejections["llm: pas une accroche exploitable"] += 1
                continue
            s.score = ScoreBreakdown(
                relevance=assessment.relevance,
                freshness=s.score.freshness,
                virality=assessment.virality,
                reliability=s.score.reliability,
                total=self._scorer.total(
                    assessment.relevance,
                    s.score.freshness,
                    assessment.virality,
                    s.score.reliability,
                ),
                explanation=assessment.explanation,
            )
            if s.score.total < self._config.scoring.min_total:
                report.rejections["llm: score final sous le seuil"] += 1
                continue
            validated.append(s)
        return validated

    def _llm_item(self, s: ScoredCandidate, max_excerpt: int) -> LlmItem:
        assert self._llm is not None
        rep = s.candidate.cluster.representative
        excerpt = truncate(rep.excerpt, max_excerpt)
        return LlmItem(
            id="",
            cache_key=cache_key(
                self._llm.system.version,
                self._llm.provider.model,
                rep.canonical_url,
                rep.title,
                excerpt,
            ),
            publisher=rep.publisher,
            reliability=rep.reliability,
            published_at=rep.published_at.strftime("%Y-%m-%d %H:%M UTC"),
            entities=tuple(sorted({e.name for e in s.candidate.entities})),
            title=rep.title,
            excerpt=excerpt,
            other_publishers=tuple(sorted(s.candidate.cluster.publishers - {rep.publisher})),
            hint_type=s.classification.type.value,
            hint_sensitive_reason=s.classification.sensitive_reason,
        )

    def _question_from(
        self, s: ScoredCandidate, assessment: Assessment, now: datetime
    ) -> QuestionCreate:
        rep = s.candidate.cluster.representative
        return QuestionCreate(
            idempotency_key=idempotency_key("llm-question", rep.canonical_url),
            theme_id=s.candidate.theme.id,
            reason=QuestionReason.AMBIGUOUS,
            question=truncate(assessment.question or "", 500),
            context=truncate(f"{rep.title} — {rep.publisher}", 1000),
            source_urls=[a.url for a in s.candidate.cluster.articles][:20],
            created_at=now,
        )

    def _write(
        self, items: list[ScoredCandidate], report: RunReport, now: datetime, dry_run: bool
    ) -> None:
        for item in items:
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
        report.results = items
        report.funnel["written"] = report.created

        if not dry_run:
            for question in report.questions:
                try:
                    self._api.create_question(question)
                except ApiError as exc:
                    report.errors.append(f"question non enregistrée : {exc}")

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
    """Assemble une opportunité ; la validation Pydantic garantit le format attendu.

    Les faits vérifiables (URL, dates, éditeurs, entités) viennent toujours des
    données collectées, jamais du modèle.
    """
    candidate = item.candidate
    rep = candidate.cluster.representative
    articles = sorted(candidate.cluster.articles, key=lambda a: (-a.reliability, a.published_at))
    if item.assessment is not None:
        summary = item.assessment.summary
    else:
        summary = rep.excerpt if len(rep.excerpt) >= 20 else f"{rep.title} — {rep.publisher}"
    reason = item.sensitive_reason
    return OpportunityCreate(
        idempotency_key=idempotency_key(candidate.theme.slug, rep.canonical_url),
        theme_id=candidate.theme.id,
        type=item.type,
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
