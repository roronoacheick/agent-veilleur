"""Outils texte partagés : nettoyage HTML, repli des accents, recherche de mots-clés."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable

_SCRIPT_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def strip_html(text: str) -> str:
    """Supprime balises, scripts, commentaires et entités HTML ; normalise les espaces."""
    text = _COMMENT.sub(" ", _SCRIPT_STYLE.sub(" ", text))
    text = html.unescape(_TAG.sub(" ", text))
    text = unicodedata.normalize("NFKC", text).replace(" ", " ")
    return _SPACES.sub(" ", text).strip()


def fold(text: str) -> str:
    """Minuscules, sans accents ni ponctuation : « L'Équipe — PSG ! » → « l equipe psg »."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _NON_ALNUM.sub(" ", without_marks).strip()


def truncate(text: str, max_chars: int) -> str:
    """Coupe proprement à la frontière d'un mot."""
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:.-")
    return f"{cut}…"


class KeywordIndex:
    """Recherche de mots-clés en début de mot, insensible à la casse et aux accents.

    ``violen`` trouve « violences », ``ballon d'or`` trouve « Ballon d'Or ».
    Un ``$`` final exige le mot entier : ``finale$`` trouve « finale » mais pas
    « finalement », ``affiche$`` ne trouve pas « affichera ».
    """

    def __init__(self, keywords: Iterable[str]) -> None:
        terms: dict[str, bool] = {}
        for keyword in keywords:
            exact = keyword.rstrip().endswith("$")
            folded = fold(keyword.rstrip().removesuffix("$"))
            if folded:
                terms[folded] = terms.get(folded, True) and exact  # le préfixe l'emporte
        parts = [
            re.escape(term) + (r"(?![a-z0-9])" if exact else "")
            for term, exact in sorted(terms.items(), key=lambda t: len(t[0]), reverse=True)
        ]
        self._pattern = re.compile(r"(?<![a-z0-9])(" + "|".join(parts) + ")") if parts else None

    def find(self, folded_text: str) -> list[str]:
        if self._pattern is None:
            return []
        return [m.group(1) for m in self._pattern.finditer(folded_text)]
