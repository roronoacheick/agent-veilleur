"""Règle 2 : ajouter une discipline = ajouter des lignes en base, zéro code modifié.

Ce test ne touche à aucun module de l'agent : il ajoute le basket via l'API puis
vérifie que l'agent le voit, avec ses entités et des sources pour le couvrir.
L'étape 2 étendra ce test jusqu'à la détection d'opportunités basket.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from veilleur.api_client import ApiClient
from veilleur.config import load_sources

ROOT = Path(__file__).resolve().parents[2]


def test_basketball_added_as_data_is_picked_up(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    assert [t.slug for t in api.list_themes()] == ["football"]

    theme = http.post(
        "/themes",
        json={"slug": "basketball", "name": "Basket", "keywords": ["basket", "NBA", "panier"]},
        headers=auth_headers,
    ).json()
    for entity in [
        {"type": "competition", "name": "Betclic Élite", "aliases": ["Pro A"]},
        {"type": "club", "name": "ASVEL", "aliases": ["LDLC ASVEL", "Villeurbanne"]},
        {"type": "player", "name": "Victor Wembanyama", "aliases": ["Wemby"]},
    ]:
        http.post("/entities", json={"theme_id": theme["id"], **entity}, headers=auth_headers)

    themes = {t.slug: t for t in api.list_themes()}
    assert set(themes) == {"football", "basketball"}

    basket_entities = api.list_entities(themes["basketball"].id)
    assert "Wemby" in {term for e in basket_entities for term in e.search_terms}

    sources = load_sources(ROOT / "config" / "sources.yaml")
    assert sources.enabled_for("basketball"), "le basket doit être couvert par au moins une source"


def test_deactivated_theme_is_ignored(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    created = http.post(
        "/themes", json={"slug": "rugby", "name": "Rugby", "active": False}, headers=auth_headers
    ).json()
    assert created["slug"] not in {t.slug for t in api.list_themes()}
    assert created["slug"] in {t.slug for t in api.list_themes(active_only=False)}
