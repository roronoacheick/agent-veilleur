"""Contrats d'entrée/sortie du LLM.

Deux niveaux de validation :
- ``BatchOutput`` : schéma envoyé au modèle (sortie JSON structurée garantie) ;
- ``Assessment`` : validation stricte item par item (bornes, cohérence). Un item
  invalide est écarté et passe en repli heuristique, sans faire échouer le lot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from veilleur.domain.models import OpportunityType

TypeLiteral = Literal[
    "scheduled_event", "anniversary", "hot_news", "human_story", "trend", "highlight_day"
]


class AssessmentOut(BaseModel):
    """Forme brute produite par le modèle (contraintes simples, compatibles JSON Schema)."""

    id: str
    is_opportunity: bool
    type: TypeLiteral
    summary: str
    relevance: int
    virality: int
    explanation: str
    sensitive: bool
    sensitive_reason: str | None
    needs_human: bool
    question: str | None
    manipulation_suspected: bool


class BatchOutput(BaseModel):
    assessments: list[AssessmentOut]


class Assessment(BaseModel):
    """Évaluation validée d'un article, prête à être fusionnée dans une opportunité."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    is_opportunity: bool
    type: OpportunityType
    summary: str = Field(min_length=20, max_length=400)
    relevance: int = Field(ge=0, le=100)
    virality: int = Field(ge=0, le=100)
    explanation: str = Field(min_length=10, max_length=200)
    sensitive: bool
    sensitive_reason: str | None = Field(default=None, max_length=200)
    needs_human: bool
    question: str | None = Field(default=None, max_length=500)
    manipulation_suspected: bool

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        if self.sensitive and not self.sensitive_reason:
            raise ValueError("sensitive sans sensitive_reason")
        if self.needs_human and not (self.question and len(self.question) >= 10):
            raise ValueError("needs_human sans question exploitable")
        return self

    @classmethod
    def from_output(cls, out: AssessmentOut) -> Assessment:
        data = out.model_dump(exclude={"id"})
        if not data["sensitive"]:
            data["sensitive_reason"] = None
        if not data["needs_human"]:
            data["question"] = None
        return cls.model_validate(data)


@dataclass(frozen=True, slots=True)
class LlmItem:
    """Article préparé pour le modèle : uniquement des extraits nettoyés."""

    id: str
    cache_key: str
    publisher: str
    reliability: float
    published_at: str
    entities: tuple[str, ...]
    title: str
    excerpt: str
    other_publishers: tuple[str, ...] = ()
    # Indices heuristiques : utilisés par le fournisseur « fake », jamais envoyés au modèle.
    hint_type: str = "hot_news"
    hint_sensitive_reason: str | None = None


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __iadd__(self, other: Usage) -> Usage:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        return self

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass(slots=True)
class ProviderResponse:
    output: BatchOutput | None
    usage: Usage
    stop_reason: str = "end_turn"
    model: str = ""
    raw_text: str = ""


@dataclass(slots=True)
class LlmStats:
    """Compteurs de sobriété d'un run, affichés dans les logs et le dashboard."""

    provider: str = ""
    model: str = ""
    prompt_version: str = ""
    prompt_sha: str = ""
    calls: int = 0
    items_sent: int = 0
    items_from_cache: int = 0
    items_fallback: int = 0
    items_invalid: int = 0
    deferred: int = 0
    failures: list[str] = field(default_factory=list)
    budget_exhausted: bool = False
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    naive_input_tokens: int = 0  # estimation si chaque article brut était envoyé seul

    @property
    def tokens_saved(self) -> int:
        spent = (
            self.usage.input_tokens + self.usage.cache_read_tokens + self.usage.cache_write_tokens
        )
        return max(0, self.naive_input_tokens - spent)

    @property
    def savings_ratio(self) -> float:
        if not self.naive_input_tokens:
            return 0.0
        return self.tokens_saved / self.naive_input_tokens
