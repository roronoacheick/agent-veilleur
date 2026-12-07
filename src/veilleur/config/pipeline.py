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


class PipelineConfig(_Cfg):
    version: int = Field(default=1, ge=1)
    collection: CollectionConfig = CollectionConfig()
    normalization: NormalizationConfig = NormalizationConfig()
    dedup: DedupConfig = DedupConfig()
    prefilter: PrefilterConfig = PrefilterConfig()
    scoring: ScoringConfig = ScoringConfig()
    classification: ClassificationConfig = ClassificationConfig()


def load_pipeline_config(path: Path) -> PipelineConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return PipelineConfig.model_validate(raw)
