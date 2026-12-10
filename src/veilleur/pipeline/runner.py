"""Orchestration d'un run complet du veilleur.

collecte → quarantaine de sécurité → normalisation → dédoublonnage → pré-filtrage
→ score heuristique → évaluation LLM (cache, lots, budget) → construction validée
→ point de reprise → écriture idempotente via l'API.

Chaque étape compte ce qui entre, ce qui sort et pourquoi elle rejette : ces
compteurs alimentent les logs de confiance et le panneau « Coût » du dashboard.
Chaque décision importante est aussi tracée dans le journal de confiance (règle 7),
et l'état du run est sauvegardé en SQLite pour reprendre après un crash (règle 9).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from veilleur.api_client import ApiError, OpportunityStore, ProfApiClient
from veilleur.collectors import CollectContext, CollectorRegistry
from veilleur.config.pipeline import PipelineConfig
from veilleur.config.sources import SourcesFile
from veilleur.domain.answers import Answers
from veilleur.domain.articles import Article, Candidate, Cluster, RawItem, Rejection
from veilleur.domain.charter import Charter, CharterDoubt, CharterGuard
from veilleur.domain.keys import idempotency_key
from veilleur.domain.matching import Ambiguity, AmbiguityDetector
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
from veilleur.runtime.journal import Journal
from veilleur.runtime.state import StateStore
from veilleur.security import InjectionDetector
from veilleur.text import truncate

log = logging.getLogger(__name__)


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
    charter: dict[str, object] | None = None
    token_window: dict[str, object] | None = None
    answers_applied: int = 0
    llm_calls_logged: int = 0  # appels LLM déjà envoyés aux logs de l'équipe

    @property
    def created(self) -> int:
        return sum(r.write_status == "created" for r in self.results)

    @property
    def duplicates(self) -> int:
        return sum(r.write_status == "duplicate" for r in self.results)

    @property
    def updated(self) -> int:
        return sum(r.write_status == "updated" for r in self.results)

    def summary(self) -> dict[str, object]:
        """Résumé compact : journal de confiance, historique SQLite, dashboard."""
        duration = (
            (self.finished_at - self.started_at).total_seconds() if self.finished_at else None
        )
        return {
            "duration_s": duration,
            "dry_run": self.dry_run,
            "funnel": dict(self.funnel),
            "rejections": dict(self.rejections),
            "created": self.created,
            "duplicates": self.duplicates,
            "updated": self.updated,
            "questions": len(self.questions),
            "security_events": len(self.security_events),
            "denied_sources": len(self.denied_sources),
            "errors": len(self.errors),
            "llm": llm_summary(self.llm),
            "charte": self.charter,
            "plafond_tokens": self.token_window,
            "reponses_appliquees": self.answers_applied,
        }


@dataclass(frozen=True, slots=True)
class ResumeResult:
    run_id: str
    stage: str
    replayed: int
    created: int
    duplicates: int
    errors: int
    abandoned: bool


def llm_summary(stats: LlmStats | None) -> dict[str, object] | None:
    if stats is None:
        return None
    return {
        "provider": stats.provider,
        "model": stats.model,
        "prompt_version": stats.prompt_version,
        "prompt_sha": stats.prompt_sha,
        "calls": stats.calls,
        "items_sent": stats.items_sent,
        "items_from_cache": stats.items_from_cache,
        "items_fallback": stats.items_fallback,
        "items_invalid": stats.items_invalid,
        "deferred": stats.deferred,
        "budget_exhausted": stats.budget_exhausted,
        "failures": list(stats.failures),
        "tokens": {
            "input": stats.usage.input_tokens,
            "output": stats.usage.output_tokens,
            "cache_read": stats.usage.cache_read_tokens,
            "cache_write": stats.usage.cache_write_tokens,
            "total": stats.usage.total,
            "naive_input_estimate": stats.naive_input_tokens,
            "saved": stats.tokens_saved,
        },
        "savings_ratio": round(stats.savings_ratio, 4),
        "cost_usd": round(stats.cost_usd, 6),
    }


def opportunity_key(candidate: Candidate) -> str:
    """Clé d'idempotence d'une opportunité : thématique + URL canonique (+ date d'événement).

    La date distingue les occurrences d'un événement récurrent (journée mondiale
    annuelle) qui partagent la même page source. Pas de clé « date + entités » seule :
    deux matchs de Ligue 1 le même jour ne citent parfois que « Ligue 1 ».
    """
    cluster = candidate.cluster
    parts = [candidate.theme.slug, cluster.representative.canonical_url]
    if cluster.event_date is not None:
        parts.append(cluster.event_date.isoformat())
    return idempotency_key(*parts)


class Pipeline:
    def __init__(
        self,
        api: OpportunityStore,
        sources: SourcesFile,
        config: PipelineConfig,
        collectors: CollectorRegistry,
        *,
        detector: InjectionDetector | None = None,
        llm: LlmScorer | None = None,
        journal: Journal | None = None,
        state: StateStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._api = api
        self._sources = sources
        self._config = config
        self._collectors = collectors
        self._detector = detector
        self._llm = llm
        self._journal = journal or Journal()
        self._state = state
        self._clock = clock
        self._classifier = Classifier(config.classification)
        self._scorer = HeuristicScorer(config.scoring)

    @property
    def journal(self) -> Journal:
        return self._journal

    def run_once(self, *, dry_run: bool = False) -> RunReport:
        now = self._clock()
        report = RunReport(run_id=uuid.uuid4().hex[:12], started_at=now, dry_run=dry_run)
        if self._llm is not None:
            report.llm = self._llm.new_stats()
        if self._state is not None:
            self._state.begin_run(report.run_id, now, dry_run=dry_run)
        self._journal.emit("run_started", run_id=report.run_id, dry_run=dry_run)
        self._api.set_cycle(report.run_id)
        try:
            self._run(report, now, dry_run)
        except Exception as exc:
            # Un échec franc est tracé ; un arrêt brutal (kill, coupure) laisse le run
            # « en cours » et sera repris par resume_interrupted().
            report.finished_at = self._clock()
            if self._state is not None:
                self._state.fail_run(report.run_id, report.finished_at, repr(exc), report.summary())
            self._journal.emit(
                "run_failed", run_id=report.run_id, error=repr(exc), summary=report.summary()
            )
            self._record_run(report, failed=repr(exc))
            raise
        report.finished_at = self._clock()
        summary = report.summary()
        if self._state is not None:
            self._state.finish_run(report.run_id, report.finished_at, summary)
            self._state.prune(report.finished_at, self._config.state.seen_retention_days)
        self._journal.emit("run_finished", run_id=report.run_id, **summary)
        self._record_run(report)
        return report

    def _record_run(self, report: RunReport, failed: str | None = None) -> None:
        """Résumé du cycle dans les logs de l'équipe (pas en essai à blanc)."""
        if report.dry_run:
            return
        calls = report.llm.call_log[report.llm_calls_logged :] if report.llm else []
        try:
            self._api.record_run(report.run_id, report.summary(), failed=failed, llm_calls=calls)
        except ApiError as exc:
            log.warning("résumé du cycle non envoyé : %s", exc)

    def _run(self, report: RunReport, now: datetime, dry_run: bool) -> None:
        answers = self._read_answers(report)
        themes = self._api.list_themes()
        entities = {t.id: self._api.list_entities(t.id) for t in themes}
        ctx = CollectContext(themes=themes, entities_by_theme=entities, now=now)
        guard = self._apply_charter(report)
        self._ask_about_uncovered_themes(ctx, report, now)
        self._ask_about_missing_facts(ctx, report, now)

        raw_items = self._collect(ctx, report)
        self._stage(report, "analyse")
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

        # Pré-filtrage par entités suivies ; un nom ambigu devient une question
        matcher = EntityMatcher(themes, entities)
        detector = AmbiguityDetector(self._api.list_entities(active_only=False))
        asked: set[str] = set()
        known = self._known_keys(now) if clusters else set()
        charter_asked: set[str] = set()
        candidates = []
        for cluster in clusters:
            candidate = matcher.to_candidate(cluster, self._config.prefilter.min_entity_matches)
            if candidate is None and self._ask_about_ambiguity(
                cluster, detector, asked, report, now
            ):
                report.rejections["prefilter: entité ambiguë, mise de côté (question posée)"] += 1
            elif candidate is None:
                report.rejections["prefilter: aucune entité suivie citée"] += 1
            elif self._already_settled(candidate, now):
                report.rejections["historique: déjà traité lors d'un run précédent"] += 1
            elif opportunity_key(candidate) in known:
                # Déjà en base (autre machine, état local perdu) : aucun appel LLM pour rien.
                report.rejections["historique: déjà en base (relu avant le LLM)"] += 1
                if self._state is not None and not dry_run:
                    rep = candidate.cluster.representative
                    self._state.settle(opportunity_key(candidate), rep.canonical_url, "known", now)
            elif cluster.representative.canonical_url in answers.refused:
                report.rejections["réponse humaine: article écarté"] += 1
            elif (
                guard is not None
                and cluster.representative.canonical_url not in answers.approved
                and self._ask_about_charter(cluster, guard, charter_asked, report, now)
            ):
                report.rejections["charte: hors budget ou trop belle, mise de côté (question)"] += 1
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
        self._stage(report, "llm")
        validated = self._assess_with_llm(scored, report, now) if self._llm else scored
        self._log_llm_calls(report)
        validated.sort(key=lambda s: s.score.total, reverse=True)
        report.funnel["validated"] = len(validated)

        self._write(validated, report, now, dry_run)

    def _window_budget_left(self, report: RunReport, now: datetime) -> int | None:
        """Plafond glissant (la nuit) : ce qui reste, d'après les logs de l'app."""
        cfg = self._llm.config if self._llm else None
        used_since = getattr(self._api, "tokens_used_since", None)
        if cfg is None or not cfg.window_token_budget or used_since is None:
            return None
        try:
            used = int(used_since(now - timedelta(hours=cfg.window_hours)))
        except ApiError as exc:
            log.warning("consommation de tokens illisible, plafond par cycle seul : %s", exc)
            return None
        left = max(0, cfg.window_token_budget - used)
        report.token_window = {
            "heures": cfg.window_hours,
            "utilises": used,
            "plafond": cfg.window_token_budget,
            "restant": left,
        }
        if not left:
            self._journal.emit(
                "llm_window_budget_exhausted", run_id=report.run_id, **report.token_window
            )
            log.warning(
                "plafond de la nuit atteint (%s/%s tokens sur %s h) : pas d'appel LLM",
                used,
                cfg.window_token_budget,
                cfg.window_hours,
            )
        return left

    def _log_llm_calls(self, report: RunReport) -> None:
        """Les appels LLM partent dès la fin de l'étape : un arrêt brutal ne les efface pas."""
        record = getattr(self._api, "record_llm_calls", None)
        if report.dry_run or report.llm is None or record is None:
            return
        calls = report.llm.call_log[report.llm_calls_logged :]
        if not calls:
            return
        try:
            record(report.run_id, calls)
            report.llm_calls_logged += len(calls)
        except ApiError as exc:
            log.warning("appels LLM non journalisés, renvoyés en fin de cycle : %s", exc)

    def _stage(self, report: RunReport, stage: str) -> None:
        if self._state is not None:
            self._state.set_stage(report.run_id, stage)

    def _known_keys(self, now: datetime) -> set[str]:
        """Clés des opportunités déjà en base, relues une fois par cycle avant le LLM.

        L'état local ne suffit pas : sur une nouvelle machine ou après la perte du volume,
        il est vide et chaque article déjà écrit repartirait au LLM. En cas d'échec de
        lecture, le cycle continue : l'écriture idempotente évite quand même le doublon.
        """
        since = now - timedelta(days=self._config.state.seen_retention_days)
        try:
            return {o.idempotency_key for o in self._api.list_opportunities(since=since, limit=500)}
        except ApiError as exc:
            log.warning("clés déjà en base non relues (%s) : on continue sans", exc)
            return set()

    def _already_settled(self, candidate: Candidate, now: datetime) -> bool:
        if self._state is None:
            return False
        outcome = self._state.settled_outcome(
            opportunity_key(candidate), now, self._config.state.seen_retention_days
        )
        return outcome is not None

    def _settle(self, s: ScoredCandidate, outcome: str, report: RunReport, now: datetime) -> None:
        if self._state is not None and not report.dry_run:
            rep = s.candidate.cluster.representative
            self._state.settle(opportunity_key(s.candidate), rep.canonical_url, outcome, now)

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
            self._journal.emit(
                "source_collected",
                run_id=report.run_id,
                source_id=source.id,
                kind=source.kind,
                reliability=source.reliability,
                items=len(result.items),
                skipped=result.skipped,
                denied=[{"url": u, "reason": r} for u, r in result.denied],
                errors=result.errors,
            )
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
                event = SecurityEvent(
                    "collect",
                    item.source_id,
                    item.url,
                    truncate(item.title, 120),
                    inspection.score,
                    inspection.summary,
                )
                report.security_events.append(event)
                self._emit_security(report, event)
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
        budget = self._window_budget_left(report, now)
        results, from_cache = self._llm.assess(list(items.values()), now, report.llm, budget)
        for call in report.llm.call_log:
            self._journal.emit(
                "llm_call",
                run_id=report.run_id,
                action=call.action,
                model=call.model,
                status=call.status,
                items=call.items,
                attempt=call.attempt,
                input_tokens=call.usage.input_tokens,
                cache_read_tokens=call.usage.cache_read_tokens,
                cache_write_tokens=call.usage.cache_write_tokens,
                output_tokens=call.usage.output_tokens,
                duration_ms=call.duration_ms,
                error=call.error,
            )
        self._journal.emit("llm_usage", run_id=report.run_id, **(llm_summary(report.llm) or {}))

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
                event = SecurityEvent(
                    "llm",
                    rep.source_id,
                    rep.url,
                    truncate(rep.title, 120),
                    0,
                    "le modèle a détecté une tentative de manipulation",
                )
                report.security_events.append(event)
                self._emit_security(report, event)
                self._settle(s, "manipulation", report, now)
                continue
            if assessment.needs_human and assessment.question:
                report.rejections["llm: information à clarifier (question posée)"] += 1
                report.questions.append(self._question_from(s, assessment, now))
                self._settle(s, "question", report, now)
                continue
            if not assessment.is_opportunity:
                report.rejections["llm: pas une accroche exploitable"] += 1
                self._emit_rejected(report, s, "pas une accroche exploitable", assessment)
                self._settle(s, "not_an_opportunity", report, now)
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
                self._emit_rejected(report, s, "score final sous le seuil", assessment)
                self._settle(s, "below_threshold", report, now)
                continue
            validated.append(s)
        return validated

    def _emit_security(self, report: RunReport, event: SecurityEvent) -> None:
        self._journal.emit(
            "security_quarantine",
            run_id=report.run_id,
            stage=event.stage,
            source_id=event.source_id,
            url=event.url,
            title=event.title,
            score=event.score,
            signals=event.signals,
        )

    def _emit_rejected(
        self, report: RunReport, s: ScoredCandidate, reason: str, assessment: Assessment
    ) -> None:
        rep = s.candidate.cluster.representative
        self._journal.emit(
            "candidate_rejected",
            run_id=report.run_id,
            url=rep.canonical_url,
            title=rep.title,
            theme=s.candidate.theme.slug,
            reason=reason,
            explanation=assessment.explanation,
            scored_by=s.scored_by,
        )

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
        ready: list[ScoredCandidate] = []
        for item in items:
            try:
                item.opportunity = build_opportunity(item, now)
            except ValidationError as exc:
                item.write_status = "error"
                report.errors.append(f"opportunité invalide non envoyée : {exc.errors()[0]}")
                continue
            if dry_run:
                item.write_status = "dry_run"
            else:
                ready.append(item)
        report.results = items

        if not dry_run:
            if self._state is not None:
                # Point de reprise : tout ce qui coûte (collecte, LLM) est fait.
                self._state.checkpoint_writes(
                    report.run_id,
                    now,
                    [i.opportunity for i in ready if i.opportunity],
                    report.questions,
                )
                self._journal.emit(
                    "checkpoint",
                    run_id=report.run_id,
                    opportunities=len(ready),
                    questions=len(report.questions),
                )
            for item in ready:
                assert item.opportunity is not None
                item.write_status = self._send_opportunity(report.run_id, item.opportunity, now)
                if item.write_status in ("created", "duplicate", "updated"):
                    self._settle(item, "written", report, now)
                self._emit_opportunity(report.run_id, item, now)
                if item.write_status == "error":
                    report.errors.append(f"écriture refusée : {item.opportunity.title}")
            for question in report.questions:
                status = self._send_question(report.run_id, question, now)
                if status == "error":
                    report.errors.append(f"question non enregistrée : {question.question[:80]}")
        report.funnel["written"] = report.created

    def _send_opportunity(self, run_id: str, opportunity: OpportunityCreate, now: datetime) -> str:
        try:
            status: str = self._api.create_opportunity(opportunity).status
        except ApiError as exc:
            log.warning("écriture refusée (%s) : %s", opportunity.idempotency_key[:12], exc)
            status = "error"
        if self._state is not None:
            self._state.mark_written(run_id, opportunity.idempotency_key, status, now)
        return status

    def _send_question(self, run_id: str, question: QuestionCreate, now: datetime) -> str:
        try:
            status: str = self._api.create_question(question).status
        except ApiError as exc:
            log.warning("question non enregistrée : %s", exc)
            status = "error"
        if self._state is not None:
            self._state.mark_written(run_id, question.idempotency_key, status, now)
        self._journal.emit(
            "question",
            run_id=run_id,
            key=question.idempotency_key,
            reason=question.reason,
            question=question.question,
            source_urls=question.source_urls,
            status=status,
        )
        return status

    def _emit_opportunity(self, run_id: str, item: ScoredCandidate, now: datetime) -> None:
        opp = item.opportunity
        assert opp is not None
        self._journal.emit(
            "opportunity",
            run_id=run_id,
            key=opp.idempotency_key,
            status=item.write_status,
            theme=item.candidate.theme.slug,
            type=opp.type,
            title=opp.title,
            score=opp.score,
            scored_by=item.scored_by,
            sensitive=opp.sensitive,
            sensitive_reason=opp.sensitive_reason,
            sources=[{"url": src.url, "publisher": src.publisher} for src in opp.sources],
            entity_ids=opp.entity_ids,
        )

    # ─── Reprise après crash (règle 9) ───────────────────────────

    def resume_interrupted(self) -> list[ResumeResult]:
        """Termine les runs interrompus à partir de leur point de reprise.

        Run interrompu pendant l'écriture : on rejoue seulement les écritures non
        cochées (ni recollecte, ni appel LLM). Interrompu avant : rien à sauver,
        le run est marqué abandonné ; le cache LLM évite de repayer les lots déjà
        évalués au run suivant.
        """
        if self._state is None:
            return []
        results = []
        for run in self._state.interrupted_runs():
            now = self._clock()
            pending = self._state.pending_writes(run.run_id)
            if run.stage != "write" and not pending:
                self._state.finish_run(
                    run.run_id, now, {"resumed": False, "interrupted_at": run.stage}, "abandoned"
                )
                self._journal.emit("run_abandoned", run_id=run.run_id, interrupted_at=run.stage)
                results.append(ResumeResult(run.run_id, run.stage, 0, 0, 0, 0, abandoned=True))
                continue
            counts: Counter[str] = Counter()
            for write in pending:
                if write.kind == "opportunity":
                    opportunity = write.opportunity()
                    status = self._send_opportunity(run.run_id, opportunity, now)
                    if status != "error" and opportunity.sources:
                        self._state.settle(
                            write.key, str(opportunity.sources[0].url), "written", now
                        )
                else:
                    status = self._send_question(run.run_id, write.question(), now)
                counts[status] += 1
            summary = {
                "resumed": True,
                "interrupted_at": run.stage,
                "previous": run.summary or None,
                "writes": self._state.write_counts(run.run_id),
                "replayed": len(pending),
                "created": counts["created"],
                "updated": counts["updated"],
                "duplicates": counts["duplicate"],
                "errors": counts["error"],
            }
            self._state.finish_run(run.run_id, now, summary, "resumed")
            try:  # le cycle interrompu finit lui aussi par un resume
                self._api.set_cycle(run.run_id)
                self._api.record_run(run.run_id, summary)
            except ApiError as exc:
                log.warning("résumé de la reprise non envoyé : %s", exc)
            result = ResumeResult(
                run.run_id,
                run.stage,
                replayed=len(pending),
                created=counts["created"],
                duplicates=counts["duplicate"],
                errors=counts["error"],
                abandoned=False,
            )
            self._journal.emit(
                "run_resumed",
                run_id=run.run_id,
                interrupted_at=run.stage,
                replayed=result.replayed,
                created=result.created,
                duplicates=result.duplicates,
                errors=result.errors,
            )
            results.append(result)
        return results

    def _ask_about_ambiguity(
        self,
        cluster: Cluster,
        detector: AmbiguityDetector,
        asked: set[str],
        report: RunReport,
        now: datetime,
    ) -> bool:
        """Règle 4 : un nom qui désigne plusieurs entités → question, jamais une supposition.

        L'article est mis de côté (aucune opportunité écrite) en attendant la réponse.
        """
        if len(asked) >= self._config.prefilter.max_ambiguity_questions:
            return False
        ambiguity = detector.find(cluster.text)
        if ambiguity is None or not ambiguity.followed:
            return False
        rep = cluster.representative
        key = idempotency_key("ambiguous-entity", rep.canonical_url)
        if self._state is not None and self._state.settled_outcome(
            key, now, self._config.state.seen_retention_days
        ):
            return True
        report.questions.append(_ambiguity_question(ambiguity, cluster, key, now))
        asked.add(key)
        if self._state is not None and not report.dry_run:
            self._state.settle(key, rep.canonical_url, "question", now)
        return True

    def _read_answers(self, report: RunReport) -> Answers:
        """Réponses humaines relues dans l'app ; appliquées dès ce cycle (pas en essai)."""
        if not isinstance(self._api, ProfApiClient) or report.dry_run:
            return Answers()
        try:
            answers = self._api.read_answers()
        except ApiError as exc:
            report.errors.append(f"réponses aux questions illisibles : {exc}")
            return Answers()
        self._api.use_answers(answers)
        report.answers_applied = answers.applied
        return answers

    def _apply_charter(self, report: RunReport) -> CharterGuard | None:
        """Relit la charte et le profil dans l'app de référence ; le LLM les reçoit aussi."""
        if not isinstance(self._api, ProfApiClient):
            return None
        try:
            charter: Charter = self._api.load_charter()
        except ApiError as exc:
            report.errors.append(f"charte illisible, cycle sans elle : {exc}")
            return None
        report.charter = charter.summary()
        if self._llm is not None:
            self._llm.use_charter(charter)
        return CharterGuard(charter, self._config.prefilter.too_good_keywords)

    def _ask_about_charter(
        self,
        cluster: Cluster,
        guard: CharterGuard,
        asked: set[str],
        report: RunReport,
        now: datetime,
    ) -> bool:
        """L'agent ne tranche pas seul : budget dépassé ou offre trop belle → question."""
        doubt = guard.check(cluster.text)
        if doubt is None:
            return False
        rep = cluster.representative
        key = idempotency_key("charter", doubt.kind, rep.canonical_url)
        if self._state is not None and self._state.settled_outcome(
            key, now, self._config.state.seen_retention_days
        ):
            return True
        if len(asked) >= self._config.prefilter.max_charter_questions:
            return True  # mis de côté quand même : la question viendra au cycle suivant
        report.questions.append(_charter_question(doubt, cluster, key, now))
        asked.add(key)
        if self._state is not None and not report.dry_run:
            self._state.settle(key, rep.canonical_url, "question", now)
        return True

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
                    subject=f"thematiques/{theme.id}",
                    created_at=now,
                )
            )

    def _ask_about_missing_facts(
        self, ctx: CollectContext, report: RunReport, now: datetime
    ) -> None:
        """Règle 4 : pas de date de fondation vérifiée → pas d'anniversaire inventé, on demande.

        Une seule question par club ; l'anniversaire reste de côté jusqu'à la réponse. Sur
        les API du prof seulement : leur référentiel ne donne aucune date, les nôtres sont
        vérifiées à la main dans config/entity_facts.yaml.
        """
        if not isinstance(self._api, ProfApiClient):
            return
        for theme in ctx.themes:
            for entity in ctx.entities_by_theme.get(theme.id, []):
                if entity.type != "club" or entity.metadata.get("founded"):
                    continue
                key = idempotency_key("missing-founding-date", entity.id)
                if self._state is not None and self._state.settled_outcome(
                    key, now, self._config.state.seen_retention_days
                ):
                    continue
                report.questions.append(
                    QuestionCreate(
                        idempotency_key=key,
                        theme_id=theme.id,
                        reason=QuestionReason.MISSING_INFO,
                        question=(
                            f"Quelle est la date exacte de fondation de « {entity.name} », "
                            "avec une source qui la prouve ?"
                        ),
                        context=(
                            "Aucune date de fondation vérifiée dans config/entity_facts.yaml : "
                            "l'agent n'invente pas de date, donc aucun anniversaire n'est "
                            "proposé pour ce club. Mis de côté en attendant la réponse ; le "
                            "reste du cycle continue."
                        ),
                        subject=f"entites/{entity.id}",
                        created_at=now,
                    )
                )
                if self._state is not None and not report.dry_run:
                    self._state.settle(key, f"entites/{entity.id}", "question", now)


def _charter_question(
    doubt: CharterDoubt, cluster: Cluster, key: str, now: datetime
) -> QuestionCreate:
    rep = cluster.representative
    question = (
        f"« {truncate(rep.title, 120)} » : {doubt.detail}. On la propose quand même ?"
        if doubt.kind == "budget"
        else f"« {truncate(rep.title, 120)} » : {doubt.detail}. Elle est fiable ?"
    )
    return QuestionCreate(
        idempotency_key=key,
        theme_id=None,
        reason=(
            QuestionReason.MISSING_INFO
            if doubt.kind == "budget"
            else QuestionReason.UNVERIFIED_SOURCE
        ),
        question=question[:500],
        context=(
            f"Charte et profil lus dans l'app de référence. Article : {rep.title} — "
            f"{rep.publisher}. L'agent ne tranche pas seul : opportunité mise de côté en "
            "attendant la réponse ; le reste du cycle continue."
        ),
        source_urls=[a.url for a in cluster.articles][:20],
        subject=rep.canonical_url[:300],
        created_at=now,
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
        idempotency_key=opportunity_key(candidate),
        theme_id=candidate.theme.id,
        type=item.type,
        title=truncate(rep.title, 200),
        summary=truncate(summary, 1000),
        entity_ids=sorted({e.id for e in candidate.entities}),
        event_date=candidate.cluster.event_date,  # fait issu d'une source structurée, jamais deviné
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


def _ambiguity_question(
    ambiguity: Ambiguity, cluster: Cluster, key: str, now: datetime
) -> QuestionCreate:
    rep = cluster.representative
    followed = " ou ".join(e.name for e in ambiguity.followed)
    owners = ", ".join(
        e.name + ("" if e.active else " (inactive, non suivie)") for e in ambiguity.entities
    )
    return QuestionCreate(
        idempotency_key=key,
        theme_id=ambiguity.followed[0].theme_id,
        reason=QuestionReason.AMBIGUOUS,
        question=truncate(
            f"L'article parle du « {ambiguity.term} » : {followed} (suivi) ou homonyme ?", 500
        ),
        context=truncate(
            f"« {ambiguity.term} » désigne plusieurs entités du référentiel : {owners}. "
            f"Article : {rep.title} — {rep.publisher}. Opportunité mise de côté en attendant "
            "la réponse ; le reste du cycle continue.",
            1000,
        ),
        source_urls=[a.url for a in cluster.articles][:20],
        subject=rep.canonical_url[:300],
        created_at=now,
    )
