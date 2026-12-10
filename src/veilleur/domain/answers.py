"""Réponses humaines aux questions de l'agent, relues dans l'app de l'équipe à chaque cycle.

Rien n'est gardé dans le conteneur : une réponse saisie dans le dashboard est relue au
cycle suivant et appliquée (date de fondation, accord ou refus sur un article).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from veilleur.text import fold

_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "janvier", "fevrier", "mars", "avril", "mai", "juin",
            "juillet", "aout", "septembre", "octobre", "novembre", "decembre",
        ]
    )
}  # fmt: skip
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_FR_NUM = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
_FR_TXT = re.compile(r"\b(\d{1,2})(?:er)?\s+([a-z]+)\s+(\d{4})\b")
_URL = re.compile(r"https://[^\s<>\"')]+")


def answer_date(text: str) -> date | None:
    """Date exacte dans une réponse : 1970-08-12, 12/08/1970 ou 12 août 1970."""
    folded = fold(text)
    try:
        if m := _ISO.search(text):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _FR_NUM.search(text):
            return date(int(m[3]), int(m[2]), int(m[1]))
        if (m := _FR_TXT.search(folded)) and m[2] in _MONTHS:
            return date(int(m[3]), _MONTHS[m[2]], int(m[1]))
    except ValueError:
        return None
    return None


def answer_url(text: str) -> str | None:
    found = _URL.search(text)
    return found.group(0).rstrip(".,;") if found else None


def answer_verdict(text: str) -> bool | None:
    """« oui… » → True, « non… » → False, sinon None (réponse à lire par un humain)."""
    first = fold(text).strip().split(maxsplit=1)
    if not first:
        return None
    word = first[0].strip(".,!:;")
    if word in ("oui", "ok", "yes", "valide", "go"):
        return True
    if word in ("non", "no", "refuse", "stop"):
        return False
    return None


@dataclass(slots=True)
class Answers:
    """Ce que les réponses humaines changent pour le cycle en cours."""

    facts: dict[int, dict[str, str]] = field(default_factory=dict)  # entité → founded, source
    approved: set[str] = field(default_factory=set)  # objet (URL) accepté malgré le doute
    refused: set[str] = field(default_factory=set)  # objet (URL) écarté par un humain
    applied: int = 0  # réponses appliquées pour la première fois à ce cycle
