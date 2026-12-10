"""Charte et profil de la startup, lus dans l'app de référence à chaque cycle.

Rien n'est recopié dans le code : le ton, les interdits, le budget et les zones viennent de
l'app. Le budget et les « offres trop belles » sont vérifiés ici ; le reste guide le LLM.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from veilleur.text import KeywordIndex, fold

_AMOUNT = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[  .]\d{3})+|\d+)(?:[,.]\d{1,2})?\s?(?:€|euros?(?![a-z])|eur(?![a-z]))",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class CharterRule:
    rubric: str
    title: str
    content: str
    network: str | None = None
    value: float | None = None


@dataclass(frozen=True, slots=True)
class Charter:
    rules: tuple[CharterRule, ...]
    profile: tuple[CharterRule, ...]
    zones: tuple[tuple[str, int], ...] = ()

    @property
    def budget_max(self) -> float | None:
        for item in self.profile:
            if item.rubric == "budget" and item.value is not None:
                return float(item.value)
        return None

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.prompt_section().encode("utf-8")).hexdigest()[:8]

    def prompt_section(self) -> str:
        lines = ["# Charte et profil de la startup (app de référence, font autorité)", ""]
        for item in (*self.profile, *self.rules):
            scope = f" ({item.network})" if item.network else ""
            value = f" [valeur : {item.value:g}]" if item.value is not None else ""
            lines.append(f"- {item.rubric}{scope} — {item.title} : {item.content}{value}")
        if self.zones:
            zones = ", ".join(f"{name} (priorité {prio})" for name, prio in self.zones)
            lines.append(f"- zones suivies, 1 = la plus prioritaire : {zones}")
        lines += [
            "",
            "Une opportunité qui va contre un interdit de la charte n'en est pas une "
            "(`is_opportunity` = false). Un doute sur la charte → `needs_human`.",
        ]
        return "\n".join(lines)

    def summary(self) -> dict[str, object]:
        return {
            "version": self.fingerprint,
            "regles": len(self.rules),
            "profil": len(self.profile),
            "budget_max": self.budget_max,
            "zones": [name for name, _ in self.zones],
        }


def amounts(text: str) -> list[float]:
    """Montants en euros cités dans un texte (« 180 € », « 1 200 euros »)."""
    found = []
    for match in _AMOUNT.finditer(text):
        digits = re.sub(r"[  .]", "", match.group(1))
        found.append(float(digits))
    return found


@dataclass(frozen=True, slots=True)
class CharterDoubt:
    kind: str  # budget | trop_belle
    detail: str


@dataclass(slots=True)
class CharterGuard:
    """Ce que l'agent ne tranche pas seul : budget dépassé, offre trop belle."""

    charter: Charter
    too_good_keywords: Iterable[str] = ()
    _too_good: KeywordIndex = field(init=False)

    def __post_init__(self) -> None:
        self._too_good = KeywordIndex(self.too_good_keywords)

    def check(self, text: str) -> CharterDoubt | None:
        budget = self.charter.budget_max
        prices = amounts(text)
        if budget is not None and prices and max(prices) > budget:
            return CharterDoubt(
                "budget",
                f"coût annoncé {max(prices):g} € > budget de {budget:g} € par événement "
                "(profil : au-delà, validation des deux cofondatrices)",
            )
        hits = self._too_good.find(fold(text))
        if hits:
            return CharterDoubt("trop_belle", f"offre qui semble trop belle (« {hits[0]} »)")
        return None
