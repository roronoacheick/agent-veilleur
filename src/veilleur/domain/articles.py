"""Objets internes du pipeline : de l'item brut collecté jusqu'au candidat pré-filtré."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from veilleur.domain.models import Entity, OpportunityType, Theme


class RawItem(BaseModel):
    """Item tel que lu dans une source, avant tout nettoyage. Contenu non fiable."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    publisher: str
    url: str
    title: str
    summary: str = ""
    published_at: datetime | None = None
    language: str = "fr"
    reliability: float = Field(ge=0.0, le=1.0)
    theme_slugs: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    query_entity_id: int | None = None
    # Données structurées (calendriers, API sportives, tendances) : des FAITS sourcés.
    event_date: date | None = None
    type_hint: OpportunityType | None = None
    popularity: float | None = Field(default=None, ge=0.0, le=1.0)


class Article(BaseModel):
    """Item normalisé : URL canonique, texte nettoyé, extrait court, date UTC."""

    model_config = ConfigDict(frozen=True)

    id: str
    url: str
    canonical_url: str
    title: str
    title_key: str
    excerpt: str
    published_at: AwareDatetime
    source_id: str
    publisher: str
    reliability: float
    language: str
    theme_slugs: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    query_entity_id: int | None = None
    event_date: date | None = None
    type_hint: OpportunityType | None = None
    popularity: float | None = None

    @property
    def text(self) -> str:
        return " ".join([self.title, self.excerpt, *self.categories])


@dataclass(slots=True)
class Cluster:
    """Articles qui parlent du même sujet (URL identique ou titres très proches)."""

    articles: list[Article] = field(default_factory=list)

    @property
    def representative(self) -> Article:
        """Choix déterministe : source la plus fiable, puis la plus ancienne, puis l'URL."""
        return min(self.articles, key=lambda a: (-a.reliability, a.published_at, a.canonical_url))

    @property
    def publishers(self) -> set[str]:
        return {a.publisher for a in self.articles}

    @property
    def latest_published_at(self) -> datetime:
        return max(a.published_at for a in self.articles)

    @property
    def text(self) -> str:
        return " ".join(a.text for a in self.articles)

    @property
    def event_date(self) -> date | None:
        """Date d'événement issue d'une source structurée, jamais devinée."""
        dates = sorted({a.event_date for a in self.articles if a.event_date})
        return dates[0] if dates else None

    @property
    def type_hint(self) -> OpportunityType | None:
        hints = [a.type_hint for a in self.articles if a.type_hint]
        return hints[0] if hints else None

    @property
    def popularity(self) -> float | None:
        values = [a.popularity for a in self.articles if a.popularity is not None]
        return max(values) if values else None


@dataclass(slots=True)
class Candidate:
    """Cluster qui cite au moins une entité suivie d'une thématique active."""

    cluster: Cluster
    theme: Theme
    entities: list[Entity]
    matched_terms: list[str]


@dataclass(frozen=True, slots=True)
class Rejection:
    stage: str
    reason: str
    url: str = ""
