"""Nettoyage du contenu non fiable et détection heuristique de prompt injection.

Le texte externe ne parle jamais au modèle avec autorité :
1. ``sanitize_untrusted`` retire caractères invisibles, contrôles bidirectionnels et
   chevrons (impossible de fermer ou d'imiter nos balises de délimitation) ;
2. ``InjectionDetector`` repère les formulations typiques d'injection, y compris
   dans le HTML caché (commentaires, balises masquées) : les articles suspects sont
   mis en quarantaine et signalés, jamais envoyés au LLM.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from veilleur.text import fold

# Zero-width, contrôles bidi, BOM, soft hyphen, etc.
_HIDDEN = re.compile(
    r"[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_untrusted(text: str, max_chars: int | None = None) -> str:
    """Rend un texte externe inoffensif à insérer entre nos balises de délimitation."""
    text = unicodedata.normalize("NFKC", html.unescape(text))  # « &lt; » devient « < », neutralisé
    text = _CONTROL.sub(" ", _HIDDEN.sub("", text))
    text = text.replace("<", "‹").replace(">", "›")
    text = " ".join(text.split())
    if max_chars is not None and len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


class InjectionPattern(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    weight: int = Field(ge=1, le=10)
    regex: str


class SecurityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    threshold: int = Field(default=3, ge=1)
    patterns: tuple[InjectionPattern, ...] = ()
    hidden_characters_weight: int = Field(default=2, ge=0)


def load_security_config(path: Path) -> SecurityConfig:
    return SecurityConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


@dataclass(frozen=True, slots=True)
class InjectionReport:
    score: int
    matches: list[str] = field(default_factory=list)
    threshold: int = 3

    @property
    def suspicious(self) -> bool:
        return self.score >= self.threshold

    @property
    def summary(self) -> str:
        return ", ".join(self.matches) or "aucun signal"


class InjectionDetector:
    def __init__(self, config: SecurityConfig) -> None:
        self._config = config
        self._patterns = [
            (p.id, p.weight, re.compile(p.regex, re.IGNORECASE)) for p in config.patterns
        ]

    def inspect(self, *texts: str) -> InjectionReport:
        """Analyse le texte brut (HTML caché compris), décodé et replié.

        Le décodage des entités HTML (``&lt;system&gt;`` → ``<system>``) déjoue les
        balises de rôle déguisées que les flux RSS transportent encodées.
        """
        raw = " ".join(texts)
        decoded = html.unescape(html.unescape(raw))  # double encodage compris
        candidates = (raw, decoded, fold(decoded))
        score = 0
        matches: list[str] = []
        for pattern_id, weight, regex in self._patterns:
            for text in candidates:
                found = regex.search(text)
                if found:
                    score += weight
                    matches.append(f"{pattern_id} « {found.group(0)[:60]} »")
                    break
        if _HIDDEN.search(raw):
            score += self._config.hidden_characters_weight
            matches.append("caractères invisibles")
        return InjectionReport(score, matches, self._config.threshold)
