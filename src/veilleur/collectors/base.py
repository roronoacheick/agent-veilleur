"""Interface commune des collectors : une source en entrée, des items bruts en sortie."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.models import Entity, Theme


@dataclass(frozen=True, slots=True)
class CollectContext:
    """Ce que l'agent sait au début d'un run : thématiques actives et entités suivies."""

    themes: list[Theme]
    entities_by_theme: dict[int, list[Entity]]
    now: datetime

    def themes_for(self, source: SourceConfig) -> list[Theme]:
        return [t for t in self.themes if source.covers(t.slug)]

    def entities_for(self, source: SourceConfig) -> list[Entity]:
        return [e for t in self.themes_for(source) for e in self.entities_by_theme.get(t.id, [])]


@dataclass(slots=True)
class CollectResult:
    items: list[RawItem] = field(default_factory=list)
    denied: list[tuple[str, str]] = field(default_factory=list)  # (url, raison)
    errors: list[str] = field(default_factory=list)
    requests: int = 0
    not_modified: int = 0
    skipped: str | None = None  # source volontairement ignorée (ex. clé d'API absente)


class Collector(ABC):
    """Un collector par type de source. Il déclare les ``kind`` qu'il sait traiter."""

    kinds: ClassVar[frozenset[str]]

    @abstractmethod
    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        """Ne lève pas : les erreurs sont rapportées dans le résultat."""
