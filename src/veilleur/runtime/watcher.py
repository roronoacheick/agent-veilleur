"""Réagir aux nouveautés du référentiel sans tout relire : ``since`` + curseur.

- le curseur est l'heure du **début** de la lecture : ce qui change pendant la lecture
  sera relu au passage suivant ;
- on relit avec une marge (``since = curseur - marge``) et on écarte ce qui a déjà été vu
  (table + id + ``updated_at``) : une écriture tardive côté serveur n'est jamais ratée ;
- le curseur et les entrées vues dans la marge sont rangés dans l'app de l'équipe (un log
  ``curseur``), pas sur le disque du conteneur : ils survivent à un redéploiement ;
- une entrée modifiée est une mise à jour de ce que l'agent connaît (même id), jamais une
  création : le cycle relit le référentiel par id, il ne crée rien pour elle.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

log = logging.getLogger(__name__)


class ChangeSource(Protocol):
    def changes_since(self, since: datetime | None) -> list[dict[str, Any]]: ...

    def load_cursor(self) -> dict[str, Any] | None: ...

    def save_cursor(self, cursor: dict[str, Any], reason: str) -> None: ...


@dataclass(frozen=True)
class Change:
    table: str
    id: int
    name: str
    kind: str
    updated_at: str

    def label(self) -> str:
        return f"{self.table}/{self.id} « {self.name} » {self.kind}"


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _token(row: dict[str, Any]) -> str:
    return f"{row['_table']}:{row['id']}:{row.get('updated_at')}"


def _change(row: dict[str, Any], since: datetime) -> Change:
    created = _parse(row.get("created_at"))
    if row.get("deleted_at"):
        kind = "supprimée"
    elif created is not None and created >= since:
        kind = "nouvelle"
    else:
        kind = "modifiée"
    name = str(row.get("nom") or row.get("slug") or row.get("url") or "")[:80]
    return Change(row["_table"], int(row["id"]), name, kind, str(row.get("updated_at")))


class ChangeWatcher:
    def __init__(
        self,
        source: ChangeSource,
        *,
        margin: timedelta = timedelta(minutes=2),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source = source
        self._margin = margin
        self._now = now
        self._cursor: datetime | None = None
        self._seen: set[str] = set()
        self._loaded = False
        self._pending: list[Change] = []

    @property
    def cursor(self) -> datetime | None:
        return self._cursor

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def take(self) -> list[Change]:
        """Nouveautés à traiter par le cycle qui démarre."""
        changes, self._pending = self._pending, []
        return changes

    def restore(self, changes: list[Change]) -> None:
        """Cycle sauté ou en échec : les nouveautés seront reprises au cycle suivant."""
        self._pending = changes + self._pending

    def _load(self) -> None:
        state = self._source.load_cursor() or {}
        self._cursor = _parse(state.get("depuis"))
        self._seen = {str(t) for t in state.get("vus") or []}
        self._loaded = True

    def _remember(self, rows: list[dict[str, Any]], started: datetime) -> None:
        floor = started - self._margin
        self._seen = {
            _token(r)
            for r in rows
            if (updated := _parse(r.get("updated_at"))) is not None and updated >= floor
        } | {t for t in self._seen if (u := _parse(t.split(":", 2)[2])) and u >= floor}

    def _save(self, cursor: datetime, reason: str) -> None:
        self._source.save_cursor({"depuis": cursor.isoformat(), "vus": sorted(self._seen)}, reason)

    def poll(self) -> list[Change]:
        """Lit ce qui a changé depuis le dernier passage ; renvoie les vraies nouveautés."""
        if not self._loaded:
            self._load()
        started = self._now()
        if self._cursor is None:
            rows = self._source.changes_since(None)
            self._cursor = started
            self._remember(rows, started)
            self._save(
                started, "Premier passage : curseur posé, référentiel lu en entier au cycle."
            )
            return []
        since = self._cursor - self._margin
        rows = self._source.changes_since(since)
        changes = [_change(r, since) for r in rows if _token(r) not in self._seen]
        self._cursor = started
        self._remember(rows, started)
        if changes:
            self._pending.extend(changes)
            self._save(started, "Nouveautés : " + " ; ".join(c.label() for c in changes))
        return changes
