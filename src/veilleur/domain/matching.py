"""Reconnaissance des entités suivies dans un texte (pré-filtrage, tendances).

C'est le filtre principal de sobriété : il s'exécute AVANT tout appel au LLM.

- Termes courts ou en capitales (« PSG », « OM », « OL ») : recherche sensible à la
  casse sur le texte original, pour éviter les faux positifs (« om » dans « nom »).
- Autres termes : recherche sur le texte replié (sans accents ni casse).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from veilleur.domain.articles import Candidate, Cluster
from veilleur.domain.models import Entity, OpportunityType, Theme
from veilleur.text import fold

_THEME_WIDE_TYPES = {OpportunityType.HIGHLIGHT_DAY, OpportunityType.ANNIVERSARY}


@dataclass(frozen=True, slots=True)
class _EntityPattern:
    entity: Entity
    exact: re.Pattern[str] | None  # sur texte original, sensible à la casse
    folded: re.Pattern[str] | None  # sur texte replié


def _is_acronym(term: str) -> bool:
    letters = term.replace(".", "").replace(" ", "")
    return len(letters) <= 3 or letters.isupper()


def _compile(entity: Entity) -> _EntityPattern:
    exact_terms = [t for t in entity.search_terms if _is_acronym(t)]
    folded_terms = [fold(t) for t in entity.search_terms if not _is_acronym(t) and fold(t)]
    exact = (
        re.compile(r"(?<!\w)(" + "|".join(map(re.escape, exact_terms)) + r")(?!\w)")
        if exact_terms
        else None
    )
    folded = (
        re.compile(
            r"(?<![a-z0-9])("
            + "|".join(map(re.escape, sorted(folded_terms, key=len, reverse=True)))
            + r")(?![a-z0-9])"
        )
        if folded_terms
        else None
    )
    return _EntityPattern(entity, exact, folded)


class EntityMatcher:
    def __init__(self, themes: Iterable[Theme], entities_by_theme: dict[int, list[Entity]]):
        self._themes = {t.id: t for t in themes if t.active}
        self._patterns = [
            _compile(e)
            for theme_id in self._themes
            for e in entities_by_theme.get(theme_id, [])
            if e.active
        ]

    def match(self, text: str) -> list[tuple[Entity, str]]:
        folded_text = fold(text)
        found: list[tuple[Entity, str]] = []
        for pattern in self._patterns:
            hit = (pattern.exact and pattern.exact.search(text)) or (
                pattern.folded and pattern.folded.search(folded_text)
            )
            if hit:
                found.append((pattern.entity, hit.group(1)))
        return found

    def to_candidate(self, cluster: Cluster, min_matches: int = 1) -> Candidate | None:
        matches = self.match(cluster.text)
        if len(matches) < min_matches:
            return self._without_entity(cluster)
        # Thématique = celle qui regroupe le plus d'entités citées ; à égalité, celle
        # que la source représentative déclare couvrir.
        rep_themes = set(cluster.representative.theme_slugs)
        votes = Counter(entity.theme_id for entity, _ in matches)
        theme_id = max(
            votes, key=lambda tid: (votes[tid], self._themes[tid].slug in rep_themes, -tid)
        )
        entities = [e for e, _ in matches if e.theme_id == theme_id]
        terms = [term for e, term in matches if e.theme_id == theme_id]
        return Candidate(cluster, self._themes[theme_id], entities, terms)

    def _without_entity(self, cluster: Cluster) -> Candidate | None:
        """Journées thématiques et anniversaires du calendrier : sujet de la discipline
        entière, sans entité précise. Accepté seulement s'il vient d'une source
        structurée (type déclaré) et vise une thématique active."""
        rep = cluster.representative
        if rep.type_hint not in _THEME_WIDE_TYPES:
            return None
        for slug in rep.theme_slugs:
            theme = next((t for t in self._themes.values() if t.slug == slug), None)
            if theme is not None:
                return Candidate(cluster, theme, [], [])
        return None


@dataclass(frozen=True, slots=True)
class Ambiguity:
    """Un terme cité qui désigne plusieurs entités du référentiel : on demande, on ne devine pas."""

    term: str
    entities: tuple[Entity, ...]

    @property
    def followed(self) -> list[Entity]:
        return [e for e in self.entities if e.active]


def _word(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")


class AmbiguityDetector:
    """Termes (nom ou alias) contenus dans les termes d'une autre entité, actives et
    inactives comprises (« Racing » : alias d'une entité, mot de « Racing Club de Lens »).
    Un texte qui cite le terme seul, sans le nom complet d'aucune entité, est ambigu."""

    def __init__(self, entities: Iterable[Entity]) -> None:
        terms = [
            (fold(t), t, e)
            for e in entities
            for t in e.search_terms
            if not _is_acronym(t) and fold(t)
        ]
        self._terms: list[tuple[re.Pattern[str], str, tuple[Entity, ...], list[str]]] = []
        for folded, original, entity in terms:
            pattern = _word(folded)
            owners = {entity.id: entity}
            longer = []
            for other_folded, _, other in terms:
                if other_folded != folded and pattern.search(other_folded):
                    owners.setdefault(other.id, other)
                    longer.append(other_folded)
            if len(owners) > 1 and any(e.active for e in owners.values()):
                ordered = tuple(sorted(owners.values(), key=lambda e: e.id))
                self._terms.append((pattern, original, ordered, longer))

    def find(self, text: str) -> Ambiguity | None:
        folded = fold(text)
        for pattern, original, owners, longer in self._terms:
            stripped = folded
            for full in sorted(longer, key=len, reverse=True):
                stripped = _word(full).sub(" ", stripped)
            if pattern.search(stripped):
                return Ambiguity(original, owners)
        return None
