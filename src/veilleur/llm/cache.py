"""Cache des évaluations LLM (SQLite) : un article déjà évalué n'est jamais renvoyé.

Clé = version du prompt + modèle + contenu de l'article : changer de prompt ou de
modèle invalide naturellement le cache.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from veilleur.llm.schemas import Assessment


def cache_key(prompt_version: str, model: str, *parts: str) -> str:
    payload = "\x1f".join([prompt_version, model, *parts])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AssessmentCache:
    def __init__(self, path: str | Path = ":memory:", ttl_hours: float = 168) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._ttl = timedelta(hours=ttl_hours)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS llm_cache ("
                " key TEXT PRIMARY KEY, created_at TEXT NOT NULL, assessment TEXT NOT NULL)"
            )
            self._conn.commit()

    def get(self, key: str, now: datetime) -> Assessment | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at, assessment FROM llm_cache WHERE key = ?", (key,)
            ).fetchone()
        if row is None or datetime.fromisoformat(row[0]) < now - self._ttl:
            return None
        return Assessment.model_validate_json(row[1])

    def put(self, key: str, assessment: Assessment, now: datetime) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO llm_cache (key, created_at, assessment) VALUES (?, ?, ?)",
                (key, now.astimezone(UTC).isoformat(), assessment.model_dump_json()),
            )
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()
