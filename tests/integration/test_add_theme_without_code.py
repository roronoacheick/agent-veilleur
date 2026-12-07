"""Règle 2 : ajouter une discipline = ajouter des lignes en base, zéro code modifié.

Ces tests ne touchent à aucun module de l'agent : ils ajoutent le basket via
l'API (comme le ferait le dashboard) puis vérifient que l'agent le voit et
produit des opportunités basket avec la même configuration.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.helpers import (
    NOW,
    ROOT,
    FakeWeb,
    make_fetcher,
    make_registry,
    pipeline_config,
    test_sources,
)
from veilleur.api_client import ApiClient
from veilleur.config import load_sources
from veilleur.pipeline import Pipeline

BASKET_ENTITIES = [
    {"type": "competition", "name": "Betclic Élite", "aliases": ["Pro A"]},
    {"type": "club", "name": "ASVEL", "aliases": ["LDLC ASVEL", "Villeurbanne"]},
    {"type": "player", "name": "Victor Wembanyama", "aliases": ["Wemby"]},
]


def add_basketball(http: TestClient, headers: dict[str, str]) -> int:
    theme = http.post(
        "/themes",
        json={"slug": "basketball", "name": "Basket", "keywords": ["basket", "NBA"]},
        headers=headers,
    ).json()
    for entity in BASKET_ENTITIES:
        http.post("/entities", json={"theme_id": theme["id"], **entity}, headers=headers)
    return int(theme["id"])


def test_basketball_added_as_data_is_picked_up(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    assert [t.slug for t in api.list_themes()] == ["football"]
    add_basketball(http, auth_headers)

    themes = {t.slug: t for t in api.list_themes()}
    assert set(themes) == {"football", "basketball"}
    basket_entities = api.list_entities(themes["basketball"].id)
    assert "Wemby" in {term for e in basket_entities for term in e.search_terms}

    project_sources = load_sources(ROOT / "config" / "sources.yaml")
    assert project_sources.enabled_for("basketball"), "un flux basket est déjà configuré"


def test_basketball_opportunities_are_detected_without_code_change(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    web = FakeWeb()
    pipeline = Pipeline(
        api, test_sources(), pipeline_config(), make_registry(make_fetcher(web)), clock=lambda: NOW
    )
    before = pipeline.run_once()
    assert web.fetched("basket.example.org/rss.xml") == []

    basket_id = add_basketball(http, auth_headers)
    after = pipeline.run_once()

    basket = api.list_opportunities(theme_id=basket_id)
    assert {o.title for o in basket} == {
        "Victor Wembanyama signe un nouveau record en NBA",
        "L'ASVEL s'impose en Betclic Élite",
    }
    assert before.created == 4
    assert after.created == 2  # seules les nouveautés basket ; le foot est déjà en base


def test_deactivated_theme_is_ignored(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    created = http.post(
        "/themes", json={"slug": "rugby", "name": "Rugby", "active": False}, headers=auth_headers
    ).json()
    assert created["slug"] not in {t.slug for t in api.list_themes()}
    assert created["slug"] in {t.slug for t in api.list_themes(active_only=False)}
