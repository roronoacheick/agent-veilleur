"""Contrat simulé de l'API pédagogique.

Volontairement indépendant des modèles de l'agent : le mock joue le rôle d'un
service externe strict. Un test de contrat vérifie que ce que l'agent envoie est
accepté ici.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    model_validator,
)

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=64)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Score = Annotated[int, Field(ge=0, le=100)]

OpportunityTypeLiteral = Literal[
    "scheduled_event", "anniversary", "hot_news", "human_story", "trend", "highlight_day"
]
QuestionReasonLiteral = Literal["ambiguous", "contradictory", "missing_info", "unverified_source"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ─── Thématiques ──────────────────────────────────────────────────


class ThemeIn(_In):
    slug: Slug
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    keywords: list[str] = Field(default_factory=list)
    zones: list[str] = Field(default_factory=list)


class ThemePatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    active: bool | None = None
    keywords: list[str] | None = None
    zones: list[str] | None = None


class ThemeOut(ThemeIn):
    id: int


# ─── Entités suivies ──────────────────────────────────────────────


class EntityIn(_In):
    theme_id: int = Field(gt=0)
    type: Slug
    name: str = Field(min_length=1, max_length=120)
    aliases: list[str] = Field(default_factory=list)
    zone: str | None = None
    active: bool = True
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class EntityPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    aliases: list[str] | None = None
    zone: str | None = None
    active: bool | None = None
    metadata: dict[str, str | int | float | bool | None] | None = None


class EntityOut(EntityIn):
    id: int


# ─── Opportunités ─────────────────────────────────────────────────


class SourceRefIn(_In):
    url: HttpUrl
    title: str = Field(min_length=1, max_length=300)
    publisher: str = Field(min_length=1, max_length=120)
    published_at: AwareDatetime
    reliability: float = Field(ge=0.0, le=1.0)


class ScoreIn(_In):
    relevance: Score
    freshness: Score
    virality: Score
    reliability: Score
    total: Score
    explanation: str = Field(min_length=10, max_length=300)


class OpportunityIn(_In):
    idempotency_key: Key
    theme_id: int = Field(gt=0)
    type: OpportunityTypeLiteral
    title: str = Field(min_length=5, max_length=200)
    summary: str = Field(min_length=20, max_length=1000)
    entity_ids: list[int] = Field(default_factory=list)
    event_date: date | None = None
    sources: list[SourceRefIn] = Field(min_length=1, max_length=20)
    score: ScoreIn
    sensitive: bool = False
    sensitive_reason: str | None = Field(default=None, max_length=300)
    detected_at: AwareDatetime

    @model_validator(mode="after")
    def _sensitive(self) -> Self:
        if self.sensitive != bool(self.sensitive_reason):
            raise ValueError("sensitive et sensitive_reason doivent être cohérents")
        return self


class OpportunityOut(OpportunityIn):
    id: int
    status: Literal["new", "planned", "rejected", "used"] = "new"
    created_at: AwareDatetime


# ─── Questions de l'agent ─────────────────────────────────────────


class QuestionIn(_In):
    idempotency_key: Key
    theme_id: int | None = Field(default=None, gt=0)
    reason: QuestionReasonLiteral
    question: str = Field(min_length=10, max_length=500)
    context: str = Field(default="", max_length=1000)
    source_urls: list[HttpUrl] = Field(default_factory=list, max_length=20)
    created_at: AwareDatetime


class QuestionOut(QuestionIn):
    id: int
    status: Literal["open", "answered", "dismissed"] = "open"


# ─── Réponses génériques ──────────────────────────────────────────


class WriteAck(BaseModel):
    id: int
    status: Literal["created", "duplicate"]


class ErrorOut(BaseModel):
    detail: str
