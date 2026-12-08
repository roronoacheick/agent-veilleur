"""Règle 2 : ajouter une discipline = ajouter des lignes en base, zéro code modifié.

Ces tests ne touchent à aucun module de l'agent : ils ajoutent le rugby via
l'API (comme le ferait le dashboard) puis vérifient que l'agent le voit et
produit des opportunités rugby avec la même configuration.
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

RUGBY_ENTITIES = [
    {"type": "competition", "name": "Top 14", "aliases": ["Top14"]},
    {"type": "club", "name": "Stade Toulousain", "aliases": ["Toulouse"]},
    {"type": "player", "name": "Antoine Dupont", "aliases": ["Dupont"]},
]


def add_rugby(http: TestClient, headers: dict[str, str]) -> int:
    theme = http.post(
        "/themes",
        json={"slug": "rugby", "name": "Rugby", "keywords": ["rugby", "XV"]},
        headers=headers,
    ).json()
    for entity in RUGBY_ENTITIES:
        http.post("/entities", json={"theme_id": theme["id"], **entity}, headers=headers)
    return int(theme["id"])


def test_rugby_added_as_data_is_picked_up(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    assert [t.slug for t in api.list_themes()] == ["football", "basketball"]
    add_rugby(http, auth_headers)

    themes = {t.slug: t for t in api.list_themes()}
    assert set(themes) == {"football", "basketball", "rugby"}
    rugby_entities = api.list_entities(themes["rugby"].id)
    assert "Dupont" in {term for e in rugby_entities for term in e.search_terms}

    project_sources = load_sources(ROOT / "config" / "sources.yaml")
    assert project_sources.enabled_for("rugby"), "un flux rugby est déjà configuré"


def test_rugby_opportunities_are_detected_without_code_change(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    web = FakeWeb()
    pipeline = Pipeline(
        api, test_sources(), pipeline_config(), make_registry(make_fetcher(web)), clock=lambda: NOW
    )
    before = pipeline.run_once()
    assert web.fetched("rugby.example.org/rss.xml") == []

    rugby_id = add_rugby(http, auth_headers)
    after = pipeline.run_once()

    rugby = api.list_opportunities(theme_id=rugby_id)
    assert {o.title for o in rugby} == {
        "Antoine Dupont élu meilleur joueur du mois en Top 14",
        "Le Stade Toulousain s'impose dans le choc du Top 14",
    }
    assert before.created == 4
    assert after.created == 2  # seules les nouveautés rugby ; le foot est déjà en base


def test_deactivated_theme_is_ignored(
    api: ApiClient, http: TestClient, auth_headers: dict[str, str]
) -> None:
    created = http.post(
        "/themes", json={"slug": "rugby", "name": "Rugby", "active": False}, headers=auth_headers
    ).json()
    assert created["slug"] not in {t.slug for t in api.list_themes()}
    assert created["slug"] in {t.slug for t in api.list_themes(active_only=False)}
