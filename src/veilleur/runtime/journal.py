"""Logs de confiance (règle 7) : chaque décision de l'agent laisse une trace JSON.

Une ligne JSON par événement, dans ``data/logs/trust-AAAA-MM-JJ.jsonl`` : début et fin
de run, sources lues ou refusées, articles mis en quarantaine, consommation du LLM
(tokens, coût), opportunités écrites avec leur score justifié, questions posées,
points de reprise. On peut ainsi répondre à « pourquoi l'agent a-t-il publié ça ? »
et « combien a coûté ce run ? » sans relancer quoi que ce soit.

Les secrets connus (clés d'API) sont masqués avant écriture, par sécurité.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TRUST_LOGGER = "veilleur.trust"
_MASK = "***"


def _default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, set | frozenset | tuple):
        return sorted(value) if isinstance(value, set | frozenset) else list(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "value"):  # Enum
        return value.value
    return str(value)


class Journal:
    """Journal en mémoire ; les sous-classes persistent les événements."""

    def __init__(
        self,
        *,
        secrets: Iterable[str] = (),
        clock: Any = None,
        mirror_to_log: bool = False,
    ) -> None:
        self._secrets = [s for s in secrets if s and len(s) >= 4]
        self._clock = clock or (lambda: datetime.now(UTC))
        self._mirror = mirror_to_log
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        record = {"ts": self._clock(), "event": event, **fields}
        line = self._scrub(json.dumps(record, ensure_ascii=False, default=_default))
        clean = json.loads(line)
        with self._lock:
            self.records.append(clean)
            self._write(line, clean)
        if self._mirror:
            logging.getLogger(TRUST_LOGGER).info(event, extra={"fields": clean})
        return clean

    def of(self, event: str) -> list[dict[str, Any]]:
        return [r for r in self.records if r["event"] == event]

    def _scrub(self, line: str) -> str:
        for secret in self._secrets:
            line = line.replace(secret, _MASK)
        return line

    def _write(self, line: str, record: dict[str, Any]) -> None:
        """Rien à persister pour le journal en mémoire."""

    def close(self) -> None:
        """Rien à fermer pour le journal en mémoire."""


class FileJournal(Journal):
    """Fichier JSONL par jour (UTC), ajouté ligne à ligne et vidé à chaque écriture."""

    def __init__(self, directory: Path, *, keep_in_memory: int = 0, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._dir = directory
        self._dir.mkdir(parents=True, exist_ok=True)
        self._keep = keep_in_memory
        self._day: str | None = None
        self._fh: Any = None

    def path_for(self, day: str) -> Path:
        return self._dir / f"trust-{day}.jsonl"

    def _write(self, line: str, record: dict[str, Any]) -> None:
        day = record["ts"][:10]
        if day != self._day:
            if self._fh:
                self._fh.close()
            self._fh = self.path_for(day).open("a", encoding="utf-8")
            self._day = day
        self._fh.write(line + "\n")
        self._fh.flush()
        if len(self.records) > self._keep:
            del self.records[: len(self.records) - self._keep]

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


# ─── Logs applicatifs (console) ──────────────────────────────────


class JsonFormatter(logging.Formatter):
    """Une ligne JSON par log : lisible par Docker, Loki, jq…"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update({k: v for k, v in fields.items() if k not in ("ts", "event")})
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=_default)


class _ScrubbingFormatter(logging.Formatter):
    """Masque les secrets connus dans la sortie formatée (message, champs, traceback)."""

    def __init__(self, inner: logging.Formatter, secrets: Iterable[str]) -> None:
        super().__init__()
        self._inner = inner
        self._secrets = [s for s in secrets if s and len(s) >= 4]

    def format(self, record: logging.LogRecord) -> str:
        out = self._inner.format(record)
        for secret in self._secrets:
            out = out.replace(secret, _MASK)
        return out


def configure_logging(
    level: str = "INFO", fmt: str = "text", *, secrets: Iterable[str] = ()
) -> None:
    handler = logging.StreamHandler(sys.stderr)
    inner: logging.Formatter = (
        JsonFormatter()
        if fmt == "json"
        else logging.Formatter("%(asctime)s %(levelname)-7s %(name)s · %(message)s", "%H:%M:%S")
    )
    # Dernière barrière : aucun secret connu ne doit apparaître dans les logs, même via
    # un message d'erreur ou une trace d'exception.
    handler.setFormatter(_ScrubbingFormatter(inner, secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Bibliothèques bavardes : seulement les avertissements.
    for noisy in ("httpx", "httpcore", "apscheduler.executors", "anthropic"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
