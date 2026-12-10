"""Réglages du pipeline, chargés depuis ``config/pipeline.yaml``."""

from __future__ import annotations

from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from veilleur.domain.models import OpportunityType


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CollectionConfig(_Cfg):
    max_items_per_source: int = Field(default=50, ge=1, le=500)
    max_queries_per_source: int = Field(default=10, ge=1, le=200)
    max_response_bytes: int = Field(default=2_000_000, ge=10_000)
    timeout_s: float = Field(default=10.0, gt=0, le=120)
    robots_ttl_hours: float = Field(default=24, gt=0)
    respect_ai_optout: bool = True
    ai_user_agents: tuple[str, ...] = ()


class NormalizationConfig(_Cfg):
    max_age_hours: float = Field(default=72, gt=0)
    max_future_minutes: float = Field(default=60, ge=0)
    max_excerpt_chars: int = Field(default=400, ge=50, le=2000)


class DedupConfig(_Cfg):
    title_similarity: float = Field(default=88, ge=50, le=100)


class PrefilterConfig(_Cfg):
    min_entity_matches: int = Field(default=1, ge=1)
    max_ambiguity_questions: int = Field(default=3, ge=0, le=20)
    max_charter_questions: int = Field(default=3, ge=0, le=20)
    too_good_keywords: list[str] = Field(default_factory=list)


class ScoreWeights(_Cfg):
    relevance: float = Field(ge=0)
    freshness: float = Field(ge=0)
    virality: float = Field(ge=0)
    reliability: float = Field(ge=0)

    @model_validator(mode="after")
    def _sum_to_one(self) -> Self:
        total = self.relevance + self.freshness + self.virality + self.reliability
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"la somme des poids doit valoir 1 (actuellement {total:.3f})")
        return self


class ScoringConfig(_Cfg):
    weights: ScoreWeights = ScoreWeights(
        relevance=0.35, freshness=0.25, virality=0.2, reliability=0.2
    )
    freshness_half_life_hours: float = Field(default=24, gt=0)
    # Événement à venir : l'actualité est d'autant plus « chaude » qu'il est proche.
    event_half_life_days: float = Field(default=3, gt=0)
    multi_source_bonus: int = Field(default=10, ge=0, le=50)
    multi_source_bonus_max: int = Field(default=20, ge=0, le=100)
    min_total: int = Field(default=40, ge=0, le=100)


class SensitiveRule(_Cfg):
    reason: str = Field(min_length=2, max_length=80)
    keywords: tuple[str, ...] = Field(min_length=1)


class ClassificationConfig(_Cfg):
    type_keywords: dict[OpportunityType, tuple[str, ...]] = Field(default_factory=dict)
    default_type: OpportunityType = OpportunityType.HOT_NEWS
    sensitive: tuple[SensitiveRule, ...] = ()


class ModelPricing(_Cfg):
    """USD par million de tokens."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)


class LlmConfig(_Cfg):
    model: str = "claude-haiku-5-5"
    groq_model: str = "openai/gpt-oss-20b"  # modèle utilisé quand le fournisseur est groq
    effort: str = Field(default="low", pattern=r"^(low|medium|high|xhigh|max)$")
    prompt_version: str = Field(default="score_v2", pattern=r"^[a-z0-9_]+$")
    batch_size: int = Field(default=8, ge=1, le=50)
    max_candidates_per_run: int = Field(default=30, ge=0, le=1000)
    max_output_tokens: int = Field(default=4000, ge=256, le=64000)
    max_excerpt_chars: int = Field(default=300, ge=50, le=2000)
    run_token_budget: int = Field(default=60000, ge=0)
    # Plafond de la nuit : tokens permis sur une fenêtre glissante (somme des cycles).
    window_token_budget: int = Field(default=0, ge=0)  # 0 = pas de plafond
    budget_window_hours: float = Field(default=24, gt=0, le=168)
    max_batch_retries: int = Field(default=1, ge=0, le=2)  # nouvel essai d'un lot mal formé
    cache_ttl_hours: float = Field(default=168, gt=0)
    pricing_usd_per_mtok: dict[str, ModelPricing] = Field(default_factory=dict)

    def model_for(self, provider: str) -> str:
        return self.groq_model if provider == "groq" else self.model


class SchedulerConfig(_Cfg):
    """Règle 3 : l'agent tourne seul, à intervalle régulier."""

    interval_minutes: int = Field(default=30, ge=1, le=1440)
    jitter_seconds: int = Field(default=60, ge=0, le=3600)
    run_on_start: bool = True
    misfire_grace_seconds: int = Field(default=300, ge=1)
    watch_seconds: int = Field(default=120, ge=0, le=3600)
    watch_margin_seconds: int = Field(default=120, ge=0, le=3600)
    soon_interval_minutes: int = Field(default=5, ge=1, le=1440)
    night_interval_minutes: int = Field(default=30, ge=1, le=1440)
    night_start_hour: int = Field(default=1, ge=0, le=23)
    night_end_hour: int = Field(default=7, ge=0, le=24)


class StateConfig(_Cfg):
    """Règle 9 : point de reprise et historique des décisions (SQLite)."""

    seen_retention_days: int = Field(default=14, ge=1, le=365)


class PipelineConfig(_Cfg):
    version: int = Field(default=1, ge=1)
    llm: LlmConfig = LlmConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    state: StateConfig = StateConfig()
    collection: CollectionConfig = CollectionConfig()
    normalization: NormalizationConfig = NormalizationConfig()
    dedup: DedupConfig = DedupConfig()
    prefilter: PrefilterConfig = PrefilterConfig()
    scoring: ScoringConfig = ScoringConfig()
    classification: ClassificationConfig = ClassificationConfig()


def load_pipeline_config(path: Path) -> PipelineConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return PipelineConfig.model_validate(raw)
