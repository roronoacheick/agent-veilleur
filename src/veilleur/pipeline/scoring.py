"""Scoring heuristique, classification et détection des sujets sensibles.

Sans LLM : rapide, gratuit, déterministe. Il sert à classer les candidats avant
l'appel au LLM (étape 3) et de solution de repli si le LLM est indisponible ou si
le budget de tokens est atteint. Tous les seuils viennent de ``pipeline.yaml``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veilleur.config.pipeline import ClassificationConfig, ScoringConfig
from veilleur.domain.articles import Candidate
from veilleur.domain.models import OpportunityType, ScoreBreakdown
from veilleur.text import KeywordIndex, fold


@dataclass(frozen=True, slots=True)
class Classification:
    type: OpportunityType
    type_keywords: list[str]
    sensitive_reason: str | None


class Classifier:
    def __init__(self, config: ClassificationConfig) -> None:
        self._default = config.default_type
        self._types = [(t, KeywordIndex(kws)) for t, kws in config.type_keywords.items()]
        self._sensitive = [(r.reason, KeywordIndex(r.keywords)) for r in config.sensitive]

    def classify(self, candidate: Candidate) -> Classification:
        text = fold(candidate.cluster.text)

        best: tuple[int, int, OpportunityType, list[str]] | None = None
        for rank, (opportunity_type, index) in enumerate(self._types):
            hits = index.find(text)
            if hits and (best is None or (len(hits), -rank) > (best[0], best[1])):
                best = (len(hits), -rank, opportunity_type, hits)
        chosen, keywords = (best[2], best[3]) if best else (self._default, [])

        reasons = []
        for reason, index in self._sensitive:
            hits = index.find(text)
            if hits:
                reasons.append(f"{reason} (« {hits[0]} »)")
        return Classification(chosen, sorted(set(keywords)), "; ".join(reasons) or None)


def _clamp(value: float) -> int:
    return max(0, min(100, round(value)))


class HeuristicScorer:
    def __init__(self, config: ScoringConfig) -> None:
        self._config = config

    def total(self, relevance: int, freshness: int, virality: int, reliability: int) -> int:
        w = self._config.weights
        return _clamp(
            w.relevance * relevance
            + w.freshness * freshness
            + w.virality * virality
            + w.reliability * reliability
        )

    def score(
        self, candidate: Candidate, classification: Classification, now: datetime
    ) -> ScoreBreakdown:
        cfg = self._config
        cluster = candidate.cluster
        rep = cluster.representative
        distinct_entities = {e.id for e in candidate.entities}
        in_title = any(fold(term) in rep.title_key for term in candidate.matched_terms)
        independent = len(cluster.publishers)

        relevance = _clamp(45 + 15 * len(distinct_entities) + (15 if in_title else 0))

        age_h = max(0.0, (now - cluster.latest_published_at).total_seconds() / 3600)
        freshness = _clamp(100 * 0.5 ** (age_h / cfg.freshness_half_life_hours))

        trend_boost = 20 if classification.type is OpportunityType.TREND else 0
        virality = _clamp(30 + 20 * (independent - 1) + 10 * len(distinct_entities) + trend_boost)

        bonus = min(cfg.multi_source_bonus * (independent - 1), cfg.multi_source_bonus_max)
        reliability = _clamp(max(a.reliability for a in cluster.articles) * 100 + bonus)

        total = self.total(relevance, freshness, virality, reliability)

        names = ", ".join(sorted({e.name for e in candidate.entities}))[:80]
        sources_txt = (
            f"confirmé par {independent} sources indépendantes"
            if independent > 1
            else f"source unique ({rep.publisher})"
        )
        explanation = (
            f"Cite {names} ; publié il y a {age_h:.0f} h ; {sources_txt} ; "
            f"fiabilité {reliability}/100."
        )
        return ScoreBreakdown(
            relevance=relevance,
            freshness=freshness,
            virality=virality,
            reliability=reliability,
            total=total,
            explanation=explanation[:300],
        )
