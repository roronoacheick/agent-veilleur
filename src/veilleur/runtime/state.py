"""Point de reprise SQLite (règle 9) : l'agent reprend où il s'était arrêté.

Trois tables :

- ``runs`` : historique des runs (statut, étape atteinte, résumé JSON) ; sert aussi
  à la frise des runs du dashboard ;
- ``pending_writes`` : le point de reprise. Juste avant d'écrire, toutes les
  opportunités et questions validées du run sont enregistrées ici en une seule
  transaction ; chaque écriture réussie est ensuite cochée. Après un crash, le
  run suivant rejoue uniquement ce qui n'a pas été coché : aucune recollecte,
  aucun nouvel appel LLM, et l'idempotence de l'API garantit zéro doublon même si
  le crash a eu lieu entre l'écriture et la coche ;
- ``seen`` : les articles déjà tranchés (écrits, refusés par le modèle, question
  posée). Ils ne sont plus réévalués d'un run à l'autre pendant la durée de
  rétention configurée (dédoublonnage inter-runs).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from veilleur.domain.models import OpportunityCreate, QuestionCreate

RunStatus = Literal["running", "completed", "failed", "resumed", "abandoned"]
WriteKind = Literal["opportunity", "question"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    stage       TEXT NOT NULL,
    dry_run     INTEGER NOT NULL DEFAULT 0,
    summary     TEXT,
    error       TEXT
);
CREATE TABLE IF NOT EXISTS pending_writes (
    run_id     TEXT NOT NULL,
    idem_key   TEXT NOT NULL,
    kind       TEXT NOT NULL,
    position   INTEGER NOT NULL,
    payload    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, idem_key)
);
CREATE TABLE IF NOT EXISTS seen (
    key      TEXT PRIMARY KEY,
    url      TEXT NOT NULL,
    outcome  TEXT NOT NULL,
    seen_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_started ON runs (started_at);
"""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class PendingWrite:
    kind: WriteKind
    key: str
    payload: str

    def opportunity(self) -> OpportunityCreate:
        return OpportunityCreate.model_validate_json(self.payload)  # revalidation stricte

    def question(self) -> QuestionCreate:
        return QuestionCreate.model_validate_json(self.payload)


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    started_at: datetime
    finished_at: datetime | None
    status: RunStatus
    stage: str
    dry_run: bool
    summary: dict[str, Any]
    error: str | None


class StateStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            self._conn.commit()
        return rows

    # ─── Runs ────────────────────────────────────────────────────

    def begin_run(self, run_id: str, now: datetime, *, dry_run: bool) -> None:
        self._exec(
            "INSERT INTO runs (run_id, started_at, status, stage, dry_run) "
            "VALUES (?, ?, 'running', 'collect', ?)",
            (run_id, _iso(now), int(dry_run)),
        )

    def set_stage(self, run_id: str, stage: str) -> None:
        self._exec("UPDATE runs SET stage = ? WHERE run_id = ?", (stage, run_id))

    def finish_run(
        self,
        run_id: str,
        now: datetime,
        summary: dict[str, Any],
        status: RunStatus = "completed",
    ) -> None:
        self._exec(
            "UPDATE runs SET status = ?, stage = 'done', finished_at = ?, summary = ? "
            "WHERE run_id = ?",
            (status, _iso(now), json.dumps(summary, ensure_ascii=False, default=str), run_id),
        )

    def fail_run(
        self, run_id: str, now: datetime, error: str, summary: dict[str, Any] | None = None
    ) -> None:
        self._exec(
            "UPDATE runs SET status = 'failed', finished_at = ?, error = ?, "
            "summary = COALESCE(?, summary) WHERE run_id = ?",
            (
                _iso(now),
                error[:2000],
                json.dumps(summary, ensure_ascii=False, default=str) if summary else None,
                run_id,
            ),
        )

    def tokens_since(self, since: datetime) -> int:
        """Tokens LLM déclarés par les cycles commencés depuis ``since`` (plafond de la nuit).

        Les essais à blanc comptent : ils paient le LLM comme les autres. Les cycles en échec
        aussi, leur résumé est gardé.
        """
        rows = self._exec(
            "SELECT COALESCE(SUM(json_extract(summary, '$.llm.tokens.total')), 0) "
            "FROM runs WHERE started_at >= ?",
            (_iso(since),),
        )
        return int(rows[0][0] or 0)

    def interrupted_runs(self) -> list[RunRecord]:
        """Runs restés « en cours » (crash, arrêt brutal) ou en échec avec écritures en attente."""
        rows = self._exec(
            "SELECT * FROM runs WHERE status = 'running' OR (status = 'failed' AND EXISTS ("
            " SELECT 1 FROM pending_writes p WHERE p.run_id = runs.run_id"
            " AND p.status = 'pending')) ORDER BY started_at"
        )
        return [self._record(r) for r in rows]

    def recent_runs(self, limit: int = 20) -> list[RunRecord]:
        rows = self._exec("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))
        return [self._record(r) for r in rows]

    def get_run(self, run_id: str) -> RunRecord | None:
        rows = self._exec("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        return self._record(rows[0]) if rows else None

    @staticmethod
    def _record(row: tuple[Any, ...]) -> RunRecord:
        run_id, started, finished, status, stage, dry_run, summary, error = row
        return RunRecord(
            run_id=run_id,
            started_at=datetime.fromisoformat(started),
            finished_at=datetime.fromisoformat(finished) if finished else None,
            status=status,
            stage=stage,
            dry_run=bool(dry_run),
            summary=json.loads(summary) if summary else {},
            error=error,
        )

    # ─── Point de reprise des écritures ──────────────────────────

    def checkpoint_writes(
        self,
        run_id: str,
        now: datetime,
        opportunities: list[OpportunityCreate],
        questions: list[QuestionCreate],
    ) -> None:
        """Enregistre tout ce qui reste à écrire, en une transaction atomique."""
        rows: list[tuple[Any, ...]] = []
        position = 0
        for kind, items in (("opportunity", opportunities), ("question", questions)):
            for item in items:
                rows.append(
                    (
                        run_id,
                        item.idempotency_key,
                        kind,
                        position,
                        item.model_dump_json(),
                        _iso(now),
                    )
                )
                position += 1
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO pending_writes "
                "(run_id, idem_key, kind, position, payload, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.execute("UPDATE runs SET stage = 'write' WHERE run_id = ?", (run_id,))

    def mark_written(self, run_id: str, key: str, status: str, now: datetime) -> None:
        self._exec(
            "UPDATE pending_writes SET status = ?, updated_at = ? "
            "WHERE run_id = ? AND idem_key = ?",
            (status, _iso(now), run_id, key),
        )

    def pending_writes(self, run_id: str) -> list[PendingWrite]:
        rows = self._exec(
            "SELECT kind, idem_key, payload FROM pending_writes "
            "WHERE run_id = ? AND status = 'pending' ORDER BY position",
            (run_id,),
        )
        return [PendingWrite(kind, key, payload) for kind, key, payload in rows]

    def write_counts(self, run_id: str) -> dict[str, int]:
        rows = self._exec(
            "SELECT status, COUNT(*) FROM pending_writes WHERE run_id = ? GROUP BY status",
            (run_id,),
        )
        return dict(rows)

    # ─── Articles déjà tranchés (dédoublonnage inter-runs) ───────

    def settle(self, key: str, url: str, outcome: str, now: datetime) -> None:
        self._exec(
            "INSERT INTO seen (key, url, outcome, seen_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET outcome = excluded.outcome, seen_at = excluded.seen_at",
            (key, url, outcome, _iso(now)),
        )

    def settled_outcome(self, key: str, now: datetime, retention_days: int) -> str | None:
        rows = self._exec("SELECT outcome, seen_at FROM seen WHERE key = ?", (key,))
        if not rows:
            return None
        outcome, seen_at = rows[0]
        if datetime.fromisoformat(seen_at) < now - timedelta(days=retention_days):
            return None
        return str(outcome)

    def prune(self, now: datetime, retention_days: int) -> int:
        """Oublie les articles tranchés trop anciens et les points de reprise soldés."""
        cutoff = _iso(now - timedelta(days=retention_days))
        with self._lock, self._conn:
            seen = self._conn.execute("DELETE FROM seen WHERE seen_at < ?", (cutoff,)).rowcount
            self._conn.execute(
                "DELETE FROM pending_writes WHERE status != 'pending' AND updated_at < ?",
                (cutoff,),
            )
        return seen

    def close(self) -> None:
        self._conn.close()
