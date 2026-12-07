"""Stockage SQLite minimal du mock (simule la base MySQL derrière l'API pédagogique)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    theme_id INTEGER NOT NULL REFERENCES themes(id),
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    theme_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    data TEXT NOT NULL
);
"""


class DuplicateKeyError(Exception):
    def __init__(self, existing_id: int) -> None:
        super().__init__(f"clé déjà existante (id={existing_id})")
        self.existing_id = existing_id


class Storage:
    """Tables JSON simples ; un verrou suffit pour un serveur de développement."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._tx() as cur:
            cur.executescript(_SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], **json.loads(row["data"])}

    # ─── Thématiques ───

    def list_themes(self, active: bool | None = None) -> list[dict[str, Any]]:
        with self._tx() as cur:
            rows = cur.execute("SELECT * FROM themes ORDER BY id").fetchall()
        themes = [self._row(r) for r in rows]
        return [t for t in themes if active is None or t["active"] == active]

    def get_theme(self, theme_id: int) -> dict[str, Any] | None:
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM themes WHERE id = ?", (theme_id,)).fetchone()
        return self._row(row) if row else None

    def create_theme(self, data: dict[str, Any]) -> int:
        with self._tx() as cur:
            existing = cur.execute(
                "SELECT id FROM themes WHERE slug = ?", (data["slug"],)
            ).fetchone()
            if existing:
                raise DuplicateKeyError(existing["id"])
            cur.execute(
                "INSERT INTO themes (slug, data) VALUES (?, ?)", (data["slug"], json.dumps(data))
            )
            return int(cur.lastrowid or 0)

    def update_theme(self, theme_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        current = self.get_theme(theme_id)
        if current is None:
            return None
        current.pop("id")
        current.update(patch)
        with self._tx() as cur:
            cur.execute("UPDATE themes SET data = ? WHERE id = ?", (json.dumps(current), theme_id))
        return {"id": theme_id, **current}

    # ─── Entités ───

    def list_entities(
        self, theme_id: int | None = None, active: bool | None = None
    ) -> list[dict[str, Any]]:
        with self._tx() as cur:
            if theme_id is None:
                rows = cur.execute("SELECT * FROM entities ORDER BY id").fetchall()
            else:
                rows = cur.execute(
                    "SELECT * FROM entities WHERE theme_id = ? ORDER BY id", (theme_id,)
                ).fetchall()
        entities = [self._row(r) for r in rows]
        return [e for e in entities if active is None or e["active"] == active]

    def get_entity(self, entity_id: int) -> dict[str, Any] | None:
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return self._row(row) if row else None

    def create_entity(self, data: dict[str, Any]) -> int:
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO entities (theme_id, data) VALUES (?, ?)",
                (data["theme_id"], json.dumps(data)),
            )
            return int(cur.lastrowid or 0)

    def update_entity(self, entity_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        current = self.get_entity(entity_id)
        if current is None:
            return None
        current.pop("id")
        current.update(patch)
        with self._tx() as cur:
            cur.execute(
                "UPDATE entities SET data = ? WHERE id = ?", (json.dumps(current), entity_id)
            )
        return {"id": entity_id, **current}

    # ─── Opportunités ───

    def create_opportunity(self, data: dict[str, Any]) -> int:
        with self._tx() as cur:
            existing = cur.execute(
                "SELECT id FROM opportunities WHERE idempotency_key = ?",
                (data["idempotency_key"],),
            ).fetchone()
            if existing:
                raise DuplicateKeyError(existing["id"])
            cur.execute(
                "INSERT INTO opportunities (idempotency_key, theme_id, created_at, data) "
                "VALUES (?, ?, ?, ?)",
                (data["idempotency_key"], data["theme_id"], data["created_at"], json.dumps(data)),
            )
            return int(cur.lastrowid or 0)

    def list_opportunities(
        self, theme_id: int | None = None, since: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM opportunities WHERE 1=1"
        params: list[Any] = []
        if theme_id is not None:
            query += " AND theme_id = ?"
            params.append(theme_id)
        if since is not None:
            query += " AND created_at >= ?"
            params.append(since)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._tx() as cur:
            rows = cur.execute(query, params).fetchall()
        return [self._row(r) for r in rows]

    def get_opportunity(self, opportunity_id: int) -> dict[str, Any] | None:
        with self._tx() as cur:
            row = cur.execute(
                "SELECT * FROM opportunities WHERE id = ?", (opportunity_id,)
            ).fetchone()
        return self._row(row) if row else None

    # ─── Questions ───

    def create_question(self, data: dict[str, Any]) -> int:
        with self._tx() as cur:
            existing = cur.execute(
                "SELECT id FROM questions WHERE idempotency_key = ?", (data["idempotency_key"],)
            ).fetchone()
            if existing:
                raise DuplicateKeyError(existing["id"])
            cur.execute(
                "INSERT INTO questions (idempotency_key, data) VALUES (?, ?)",
                (data["idempotency_key"], json.dumps(data)),
            )
            return int(cur.lastrowid or 0)

    def list_questions(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._tx() as cur:
            rows = cur.execute("SELECT * FROM questions ORDER BY id DESC").fetchall()
        questions = [self._row(r) for r in rows]
        return [q for q in questions if status is None or q["status"] == status]

    def is_empty(self) -> bool:
        with self._tx() as cur:
            return cur.execute("SELECT COUNT(*) FROM themes").fetchone()[0] == 0
