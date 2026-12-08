"""Registre des sources autorisées, chargé depuis ``config/sources.yaml``.

Ajouter une source (ou une discipline entière) = ajouter une entrée dans le YAML.
Le type ``kind`` est une simple chaîne : chaque collector déclare les ``kind`` qu'il sait traiter.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

ALL_THEMES = "*"
# Types de source lus localement (fichier de configuration) : pas d'URL.
LOCAL_KINDS = frozenset({"calendar", "entity_anniversaries"})


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=64)
    name: str = Field(min_length=2, max_length=120)
    kind: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    url: HttpUrl | None = None
    url_template: str | None = Field(default=None, description="URL avec {query}")
    themes: tuple[str, ...] = Field(min_length=1, description="slugs de thématiques, ou '*'")
    language: str = Field(default="fr", pattern=r"^[a-z]{2}$")
    reliability: float = Field(ge=0.0, le=1.0, description="score de fiabilité configurable")
    rate_limit_per_min: int = Field(default=30, ge=1, le=600)
    enabled: bool = True
    # Réglages propres au collector (ligues suivies, horizon en jours...). Chaque
    # collector les valide avec son propre modèle Pydantic.
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_url(self) -> Self:
        if self.url is not None and self.url_template is not None:
            raise ValueError("une source définit 'url' ou 'url_template', pas les deux")
        if self.kind not in LOCAL_KINDS and self.url is None and self.url_template is None:
            raise ValueError("une source web doit définir 'url' ou 'url_template'")
        if self.url_template is not None and "{query}" not in self.url_template:
            raise ValueError("'url_template' doit contenir le marqueur {query}")
        return self

    def covers(self, theme_slug: str) -> bool:
        return ALL_THEMES in self.themes or theme_slug in self.themes


class SourcesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    sources: list[SourceConfig]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [s.id for s in self.sources]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"identifiants de source en double : {sorted(duplicates)}")
        return self

    def enabled_for(self, theme_slug: str) -> list[SourceConfig]:
        return [s for s in self.sources if s.enabled and s.covers(theme_slug)]


def load_sources(path: Path) -> SourcesFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return SourcesFile.model_validate(raw)
