"""Étape 6 : dashboard (rendu, filtres, sécurité de l'affichage, actions humaines)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers import NOW
from veilleur.api_client import ApiClient
from veilleur.dashboard import DashboardData, JournalReader, JournalTail, RunTrigger, create_app
from veilleur.domain import OpportunityCreate
from veilleur.runtime import FileJournal, StateStore

HX = {"HX-Request": "true"}


@pytest.fixture
def journal_dir(tmp_path: Path) -> Path:
    return tmp_path / "logs"


@pytest.fixture
def state() -> StateStore:
    store = StateStore()
    # Run récent par rapport à l'horloge réelle : les KPI ne comptent que les 24 dernières heures.
    recent = datetime.now(UTC) - timedelta(hours=1)
    store.begin_run("run-1", recent, dry_run=False)
    store.finish_run(
        "run-1",
        recent,
        {
            "created": 3,
            "duplicates": 1,
            "funnel": {"collected": 100, "candidates": 30},
            "security_events": 2,
            "llm": {
                "cost_usd": 0.0014,
                "tokens": {
                    "input": 4000,
                    "output": 1800,
                    "cache_read": 2600,
                    "total": 8400,
                    "naive_input_estimate": 50000,
                    "saved": 46000,
                },
            },
        },
    )
    return store


@pytest.fixture
def data(api: ApiClient, state: StateStore, journal_dir: Path) -> DashboardData:
    journal = FileJournal(journal_dir)
    journal.emit(
        "security_quarantine",
        run_id="run-1",
        stage="collect",
        source_id="trap",
        url="https://trap.example.org/a",
        title="<img src=x onerror=alert(1)> article piégé",
        score=8,
        signals="ignore_instructions « ignore tes instructions », jailbreak « developer mode »",
    )
    journal.emit(
        "source_collected",
        run_id="run-1",
        source_id="rmc",
        kind="rss",
        items=0,
        skipped=None,
        denied=[{"url": "https://rmc.example/rss", "reason": "l'éditeur refuse les agents IA"}],
        errors=[],
    )
    journal.emit(
        "source_collected",
        run_id="run-1",
        source_id="lequipe",
        kind="rss",
        items=50,
        skipped=None,
        denied=[],
        errors=[],
    )
    journal.close()
    return DashboardData(api, state, JournalReader(journal_dir))


@pytest.fixture
def client(data: DashboardData) -> Iterator[TestClient]:
    with TestClient(create_app(data, run_trigger=RunTrigger(lambda: "ok"))) as test_client:
        yield test_client


def test_page_and_every_panel_render(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "Salle de contrôle" in page.text
    for panel in ("kpis", "feed", "questions", "security", "sources", "runs", "live", "admin"):
        response = client.get(f"/partials/{panel}")
        assert response.status_code == 200, panel


def test_kpis_show_cost_and_savings(client: TestClient) -> None:
    html = client.get("/partials/kpis").text
    assert "0.0014 $" in html
    assert "92 %" in html  # 46 000 tokens économisés sur 50 000


def test_feed_filters_and_justified_score(
    client: TestClient, api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity(title="Classique PSG – OM dimanche soir"))
    api.create_opportunity(
        make_opportunity(
            title="Décès d'un ancien gardien du club",
            type="hot_news",
            sensitive=True,
            sensitive_reason="décès",
        )
    )
    html = client.get("/partials/feed").text
    assert "Classique PSG – OM dimanche soir" in html
    assert "Affiche la plus suivie du championnat" in html  # score justifié
    assert "Pourquoi sensible : décès" in html

    hidden = client.get("/partials/feed", params={"sensitive": "hide"}).text
    assert "Décès" not in hidden
    only_events = client.get("/partials/feed", params={"type": "scheduled_event"}).text
    assert "Classique" in only_events
    assert "Décès" not in only_events
    searched = client.get("/partials/feed", params={"q": "gardien"}).text
    assert "Décès" in searched
    assert "Classique PSG – OM dimanche soir" not in searched
    assert "Aucune opportunité" in client.get("/partials/feed", params={"min_score": 99}).text


def test_collected_content_is_escaped_never_executed(
    client: TestClient, api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity(title="<script>alert('xss')</script> PSG"))
    feed = client.get("/partials/feed").text
    assert "<script>alert" not in feed
    assert "&lt;script&gt;" in feed
    security = client.get("/partials/security").text
    assert "<img src=x" not in security
    assert "&lt;img" in security


def test_external_links_are_isolated(
    client: TestClient, api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity())
    html = client.get("/partials/feed").text
    assert 'rel="noopener noreferrer nofollow"' in html


def test_security_and_sources_panels(client: TestClient) -> None:
    security = client.get("/partials/security").text
    assert "ignore_instructions" in security
    assert "refuse les agents IA" in security
    sources = client.get("/partials/sources").text
    assert sources.index("rmc") < sources.index("lequipe")  # les problèmes d'abord
    assert "REFUSÉE" in sources


def test_costs_endpoint_feeds_the_charts(client: TestClient) -> None:
    [point] = client.get("/api/costs").json()
    assert point["cost_usd"] == 0.0014
    assert point["input_tokens"] == 4000
    assert point["saved_tokens"] == 46000


def test_funnel_accounts_for_every_collected_article(client: TestClient, state: StateStore) -> None:
    latest = datetime.now(UTC)
    state.begin_run("run-2", latest, dry_run=False)
    state.finish_run(
        "run-2",
        latest,
        {
            "created": 3,
            "duplicates": 1,
            "funnel": {"collected": 113, "safe": 111, "candidates": 30},
            "rejections": {
                "security: injection suspectée (quarantaine)": 2,
                "normalize: article trop ancien": 4,
                "historique: déjà traité lors d'un run précédent": 10,
                "prefilter: aucune entité suivie citée": 61,
                "llm: reporté au prochain run (quota par run)": 5,
                "llm: information à clarifier (question posée)": 1,
                "llm: pas une accroche exploitable": 6,
            },
            "llm": {
                "items_sent": 12,
                "cost_usd": 0.0014,
                "tokens": {"naive_input_estimate": 50000, "saved": 46000},
            },
        },
    )
    funnel = client.get("/api/funnel").json()
    assert funnel["run_id"] == "run-2"
    groups = {g["key"]: g["count"] for g in funnel["groups"]}
    assert sum(groups.values()) == funnel["collected"] == 113
    assert groups["quarantine"] == 2
    assert groups["offtopic"] == 61
    assert groups["created"] == 3
    assert groups["merged"] == 113 - (2 + 4 + 10 + 61 + 5 + 1 + 6 + 1 + 3)
    assert funnel["llm"]["sent"] == 12
    assert funnel["llm"]["saved_ratio"] == pytest.approx(0.92)
    assert funnel["gates"][5] == "LLM"


def test_field_endpoint_follows_feed_filters(
    client: TestClient, api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity(title="<b>Classique</b> PSG – OM dimanche soir"))
    api.create_opportunity(
        make_opportunity(
            title="Décès d'un ancien gardien du club",
            type="hot_news",
            sensitive=True,
            sensitive_reason="décès",
        )
    )
    everything = client.get("/api/field").json()
    assert everything["surface"] == "all"
    assert {i["type"] for i in everything["items"]} == {"scheduled_event", "hot_news"}
    item = next(i for i in everything["items"] if i["sensitive"])
    assert item["sensitive_reason"] == "décès"
    assert item["theme"] == "football"
    assert item["url"].startswith("https://")
    # Données brutes : l'échappement se fait à l'affichage (textContent), pas ici.
    assert any(i["title"].startswith("<b>") for i in everything["items"])

    football = client.get("/api/field", params={"theme": "football", "sensitive": "hide"}).json()
    assert football["surface"] == "football"
    assert [i["sensitive"] for i in football["items"]] == [False]
    assert client.get("/api/field", params={"theme": "curling"}).json()["items"] == []


# ─── Actions humaines ───


def test_writes_require_the_dashboard(client: TestClient) -> None:
    response = client.post("/admin/themes", data={"slug": "handball", "name": "Handball"})
    assert response.status_code == 403  # formulaire d'un autre site : refusé


def test_adding_a_sport_from_the_dashboard(client: TestClient, api: ApiClient) -> None:
    response = client.post(
        "/admin/themes",
        data={"slug": "Handball", "name": "Handball", "keywords": "hand, handball"},
        headers=HX,
    )
    assert response.status_code == 200
    assert response.headers["HX-Trigger"] == "themes-changed"
    theme = next(t for t in api.list_themes() if t.slug == "handball")
    assert theme.keywords == ["hand", "handball"]

    client.post(
        "/admin/entities",
        data={"theme_id": theme.id, "name": "Montpellier HB", "type": "club", "aliases": "MHB"},
        headers=HX,
    )
    entity = next(e for e in api.list_entities(theme.id))
    assert entity.aliases == ["MHB"]

    client.post(f"/admin/entities/{entity.id}/toggle", data={"active": "false"}, headers=HX)
    assert api.list_entities(theme.id) == []  # désactivée : plus suivie
    client.post(f"/admin/themes/{theme.id}/toggle", data={"active": "false"}, headers=HX)
    assert all(t.slug != "handball" for t in api.list_themes())


def test_invalid_input_is_explained_not_sent(client: TestClient, api: ApiClient) -> None:
    before = len(api.list_themes(active_only=False))
    html = client.post("/admin/themes", data={"slug": "pas un slug!", "name": "X"}, headers=HX).text
    assert "Saisie invalide" in html
    assert len(api.list_themes(active_only=False)) == before


def test_api_refusal_is_shown(client: TestClient) -> None:
    html = client.post(
        "/admin/themes", data={"slug": "football", "name": "Doublon"}, headers=HX
    ).text
    assert "Refus de l&#39;API" in html


def test_manual_run_is_single_flight() -> None:
    release = threading.Event()
    calls: list[int] = []

    def slow() -> str:
        calls.append(1)
        release.wait(timeout=5)
        return "fini"

    trigger = RunTrigger(slow)
    assert trigger.start()
    assert trigger.busy
    assert not trigger.start()  # un seul run à la fois
    release.set()
    for _ in range(100):
        if not trigger.busy:
            break
        threading.Event().wait(0.02)
    assert trigger.last_message == "fini"
    assert calls == [1]


# ─── Flux en direct ───


def test_journal_tail_streams_only_new_complete_lines(journal_dir: Path) -> None:
    journal = FileJournal(journal_dir, clock=lambda: NOW)
    journal.emit("run_started", run_id="old")
    tail = JournalTail(JournalReader(journal_dir))
    assert tail.poll() == []  # l'historique n'est pas rejoué

    journal.emit("opportunity", run_id="r2", title="Nouvelle", status="created")
    path = journal_dir / "trust-2026-12-07.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"event": "partiel"')  # ligne en cours d'écriture
    events: list[dict[str, Any]] = tail.poll()
    assert [e["event"] for e in events] == ["opportunity"]
    with path.open("a", encoding="utf-8") as fh:
        fh.write(', "run_id": "r3"}\n')
    assert [e["event"] for e in tail.poll()] == ["partiel"]
    journal.close()


def test_live_partial_embeds_escaped_json(client: TestClient) -> None:
    html = client.get("/partials/live").text
    start = html.index(">") + 1
    payload = html[start : html.rindex("</script>")]
    assert "</" not in payload  # impossible de fermer la balise script depuis les données
    events = json.loads(payload)
    assert events[0]["event"] == "security_quarantine"


def test_radar_receives_source_scans_and_page_ships_it(client: TestClient) -> None:
    from veilleur.dashboard.app import LIVE_EVENTS

    # Le radar du bandeau s'allume sur ces événements du flux SSE.
    assert {"source_collected", "opportunity", "security_quarantine"} <= LIVE_EVENTS
    page = client.get("/").text
    assert 'id="radar"' in page
    assert client.get("/static/radar.js").status_code == 200


def test_graph_links_entities_that_share_an_opportunity(
    client: TestClient, api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity(title="Classique PSG – OM dimanche soir"))
    api.create_opportunity(
        make_opportunity(title="Le PSG prolonge son capitaine", entity_ids=[7], type="hot_news")
    )
    graph = client.get("/api/graph").json()
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert graph["opportunities"] == 2
    assert nodes["e7"]["count"] == 2
    assert nodes["e8"]["count"] == 1
    assert nodes["e7"]["best_score"] == 87
    shared = [link for link in graph["links"] if link["kind"] == "shared"]
    assert shared == [{"source": "e7", "target": "e8", "kind": "shared", "weight": 1}]
    hub = nodes["t1"]
    assert hub["type"] == "theme"
    assert hub["count"] == 3
    # Les filtres du flux s'appliquent : un type sans entité commune ne garde aucun lien.
    filtered = client.get("/api/graph", params={"type": "hot_news"}).json()
    assert [n["id"] for n in filtered["nodes"] if n["type"] != "theme"] == ["e7"]
    assert all(link["kind"] == "theme" for link in filtered["links"])
