"""Modèles métier échangés avec l'API de la base d'opportunités.

Ces modèles sont la seule porte d'entrée vers l'API : tout objet envoyé est
validé ici (``extra="forbid"``, bornes, cohérence), une donnée invalide n'est
jamais envoyée.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Self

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
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Score = Annotated[int, Field(ge=0, le=100)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Lenient(BaseModel):
    """Lecture : on tolère des champs supplémentaires ajoutés côté API."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


# ─── Lecture : ce que l'agent lit en base ──────────────────────────


class Theme(_Lenient):
    id: int = Field(gt=0)
    slug: Slug
    name: str = Field(min_length=1)
    active: bool
    keywords: list[str] = Field(default_factory=list)
    zones: list[str] = Field(default_factory=list)


class Entity(_Lenient):
    id: int = Field(gt=0)
    theme_id: int = Field(gt=0)
    type: Slug = Field(description="club, team, competition, player, event... (donnée, pas code)")
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    zone: str | None = None
    active: bool = True
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @property
    def search_terms(self) -> list[str]:
        """Nom + alias, dédoublonnés, utilisés pour le pré-filtrage par mots-clés."""
        seen: dict[str, str] = {}
        for term in [self.name, *self.aliases]:
            if term.strip():
                seen.setdefault(term.strip().casefold(), term.strip())
        return list(seen.values())


# ─── Écriture : ce que l'agent alimente ───────────────────────────


class OpportunityType(StrEnum):
    """Les 6 familles d'accroches décrites dans la fiche de mission."""

    SCHEDULED_EVENT = "scheduled_event"
    ANNIVERSARY = "anniversary"
    HOT_NEWS = "hot_news"
    HUMAN_STORY = "human_story"
    TREND = "trend"
    HIGHLIGHT_DAY = "highlight_day"


class SourceRef(_Strict):
    url: HttpUrl
    title: str = Field(min_length=1, max_length=300)
    publisher: str = Field(min_length=1, max_length=120)
    published_at: AwareDatetime
    reliability: float = Field(ge=0.0, le=1.0)


class ScoreBreakdown(_Strict):
    relevance: Score
    freshness: Score
    virality: Score
    reliability: Score
    total: Score
    explanation: str = Field(min_length=10, max_length=300, description="justification en 1 phrase")


class OpportunityCreate(_Strict):
    idempotency_key: IdempotencyKey
    theme_id: int = Field(gt=0)
    type: OpportunityType
    title: str = Field(min_length=5, max_length=200)
    summary: str = Field(min_length=20, max_length=1000)
    entity_ids: list[int] = Field(default_factory=list)
    event_date: date | None = None
    sources: list[SourceRef] = Field(min_length=1, max_length=20)
    score: ScoreBreakdown
    sensitive: bool = False
    sensitive_reason: str | None = Field(default=None, max_length=300)
    detected_at: AwareDatetime

    @model_validator(mode="after")
    def _sensitive_consistency(self) -> Self:
        if self.sensitive and not (self.sensitive_reason and self.sensitive_reason.strip()):
            raise ValueError("un sujet 'sensible' doit avoir une 'sensitive_reason'")
        if not self.sensitive and self.sensitive_reason is not None:
            raise ValueError("'sensitive_reason' n'est permise que si 'sensitive' est vrai")
        return self


class Opportunity(OpportunityCreate):
    """Opportunité telle que relue depuis l'API."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int = Field(gt=0)
    status: str = "new"
    created_at: AwareDatetime


# ─── Administration (dashboard) : thématiques et entités, saisies par un humain ──


class ThemeCreate(_Strict):
    slug: Slug
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    keywords: list[str] = Field(default_factory=list, max_length=50)
    zones: list[str] = Field(default_factory=list, max_length=20)


class ThemeUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    active: bool | None = None
    keywords: list[str] | None = Field(default=None, max_length=50)
    zones: list[str] | None = Field(default=None, max_length=20)


class EntityCreate(_Strict):
    theme_id: int = Field(gt=0)
    type: Slug
    name: str = Field(min_length=1, max_length=120)
    aliases: list[str] = Field(default_factory=list, max_length=30)
    zone: str | None = Field(default=None, max_length=20)
    active: bool = True


class EntityUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    aliases: list[str] | None = Field(default=None, max_length=30)
    zone: str | None = Field(default=None, max_length=20)
    active: bool | None = None
    # Remplace toutes les métadonnées (ex. founded / born + source_url) : fusionner avant.
    metadata: dict[str, str | int | float | bool | None] | None = None


class QuestionReason(StrEnum):
    AMBIGUOUS = "ambiguous"
    CONTRADICTORY = "contradictory"
    MISSING_INFO = "missing_info"
    UNVERIFIED_SOURCE = "unverified_source"


class QuestionCreate(_Strict):
    """Information floue : l'agent pose une question au lieu de deviner."""

    idempotency_key: IdempotencyKey
    theme_id: int | None = Field(default=None, gt=0)
    reason: QuestionReason
    question: str = Field(min_length=10, max_length=500)
    context: str = Field(default="", max_length=1000)
    source_urls: list[HttpUrl] = Field(default_factory=list, max_length=20)
    subject: str | None = Field(default=None, max_length=300)
    created_at: AwareDatetime


class Question(QuestionCreate):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int = Field(gt=0)
    status: str = "open"
    answer: str | None = None  # réponse saisie par un humain (app de l'équipe)
