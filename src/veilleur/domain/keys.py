"""Clés d'idempotence : la même opportunité produit toujours la même clé."""

from __future__ import annotations

import hashlib
import unicodedata


def _normalize(part: object) -> str:
    text = unicodedata.normalize("NFKC", str(part)).casefold()
    return " ".join(text.split())


def idempotency_key(*parts: object) -> str:
    """SHA-256 des éléments normalisés (casse, espaces, unicode) joints par un séparateur."""
    if not parts:
        raise ValueError("au moins un élément est requis pour construire une clé")
    payload = "\x1f".join(_normalize(p) for p in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
