"""Étape 5 : calendrier, API sportives et tendances (données structurées sourcées)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.helpers import NOW, FakeWeb, make_fetcher, pipeline_config
from veilleur.api_client import ApiClient
from veilleur.collectors import (
    CalendarCollector,
    CollectContext,
    CollectorRegistry,
    EntityAnniversaryCollector,
    FootballDataCollector,
    TheSportsDbCollector,
    WikipediaTopCollector,
)
from veilleur.config import SourceConfig, SourcesFile
from veilleur.domain import OpportunityType
from veilleur.pipeline import Pipeline
from veilleur.security import parse_content_signals

TSDB = "https://www.thesportsdb.com/api/v1/json"
FD = "https://api.football-data.org/v4"
WIKI = "https://wikimedia.org/api/rest_v1/metrics/pageviews/top"


def source(**data: Any) -> SourceConfig:
    base: dict[str, Any] = {
        "id": "src",
        "name": "Source",
        "themes": ["football"],
        "reliability": 0.9,
    }
    return SourceConfig.model_validate({**base, **data})


@pytest.fixture
def ctx(api: ApiClient) -> CollectContext:
    themes = api.list_themes()
    return CollectContext(themes, {t.id: api.list_entities(t.id) for t in themes}, NOW)


def json_response(payload: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(payload).encode())


def tsdb_event(event_id: str, home: str, away: str, day: str) -> dict[str, Any]:
    return {
        "idEvent": event_id,
        "strHomeTeam": home,
        "strAwayTeam": away,
        "strLeague": "French Ligue 1",
        "dateEvent": day,
        "strTime": "20:00:00",
        "strVenue": "Parc des Princes",
        "intRound": "15",
        "strUnknownField": "ignoré",
    }


# ─── Calendrier éditorial ───


def write_calendar(tmp_path: Path, events: list[dict[str, Any]]) -> Path:
    (tmp_path / "calendar.yaml").write_text(
        json.dumps({"version": 1, "events": events}), encoding="utf-8"
    )
    return tmp_path


def calendar_event(**data: Any) -> dict[str, Any]:
    return {
        "id": "journee",
        "title": "Journée mondiale du football",
        "description": "Journée proclamée par les Nations unies.",
        "month_day": "12-15",
        "type": "highlight_day",
        "themes": ["football"],
        "source_url": "https://www.un.org/en/observances/football-day",
        "publisher": "Nations unies",
        **data,
    }


def test_calendar_proposes_upcoming_sourced_events_only(
    tmp_path: Path, ctx: CollectContext
) -> None:
    config_dir = write_calendar(
        tmp_path,
        [
            calendar_event(),  # dans 8 jours : retenu
            calendar_event(id="loin", month_day="03-01"),  # trop loin
            calendar_event(id="basket", themes=["basketball"]),  # thématique inactive
            calendar_event(id="passe", month_day=None, date="2026-12-01"),  # passé
        ],
    )
    result = CalendarCollector(config_dir).collect(
        source(kind="calendar", themes=["*"], params={"lookahead_days": 14}), ctx
    )
    assert result.errors == []
    [item] = result.items
    assert item.event_date == date(2026, 12, 15)
    assert item.type_hint is OpportunityType.HIGHLIGHT_DAY
    assert item.url == "https://www.un.org/en/observances/football-day"
    assert item.summary.startswith("Le 15/12/2026")


def test_calendar_entry_without_source_is_refused(tmp_path: Path, ctx: CollectContext) -> None:
    event = calendar_event()
    del event["source_url"]
    config_dir = write_calendar(tmp_path, [event])
    result = CalendarCollector(config_dir).collect(source(kind="calendar"), ctx)
    assert result.items == []
    assert "calendrier illisible" in result.errors[0]


def test_project_calendar_file_is_valid_and_sourced(ctx: CollectContext) -> None:
    config_dir = Path(__file__).resolve().parents[2] / "config"
    result = CalendarCollector(config_dir).collect(
        source(kind="calendar", themes=["*"], params={"lookahead_days": 365}), ctx
    )
    assert result.errors == []
    assert result.items
    assert all(i.url.startswith("https://") for i in result.items)


def test_calendar_anniversary_counts_the_years_itself(tmp_path: Path, ctx: CollectContext) -> None:
    config_dir = write_calendar(
        tmp_path,
        [
            calendar_event(
                id="finale",
                title="Victoire en finale",
                month_day=None,
                since="2016-12-10",
                type="anniversary",
            )
        ],
    )
    result = CalendarCollector(config_dir).collect(
        source(kind="calendar", params={"lookahead_days": 14}), ctx
    )
    [item] = result.items
    assert item.event_date == date(2026, 12, 10)
    assert item.title == "10 ans : Victoire en finale"
    assert "10e anniversaire (10/12/2016)" in item.summary
    assert item.type_hint is OpportunityType.ANNIVERSARY
    assert item.popularity == 0.85  # anniversaire rond : meilleure accroche


@pytest.mark.parametrize(
    "event",
    [
        {"since": "2016-12-10", "type": "highlight_day"},  # since réservé aux anniversaires
        {"since": "2016-12-10", "type": "anniversary", "month_day": "12-10"},  # deux dates
    ],
)
def test_calendar_rejects_ambiguous_anniversaries(
    tmp_path: Path, ctx: CollectContext, event: dict[str, Any]
) -> None:
    config_dir = write_calendar(tmp_path, [calendar_event(**{"month_day": None, **event})])
    result = CalendarCollector(config_dir).collect(source(kind="calendar"), ctx)
    assert result.items == []
    assert "calendrier illisible" in result.errors[0]


# ─── Anniversaires des entités suivies (métadonnées en base) ───


def test_entity_birthdays_come_from_tracked_entities(ctx: CollectContext) -> None:
    # Données de démarrage : Mbappé (né le 20/12/1998) a une date exacte et sa source ;
    # le Stade rennais (fondé un 10 mars) est hors fenêtre ; le PSG n'a qu'une année.
    result = EntityAnniversaryCollector().collect(
        source(kind="entity_anniversaries", params={"lookahead_days": 14}), ctx
    )
    assert result.errors == []
    [item] = result.items
    assert item.title == "Kylian Mbappé fête ses 28 ans"
    assert item.event_date == date(2026, 12, 20)
    assert item.url == "https://fr.wikipedia.org/wiki/Kylian_Mbapp%C3%A9"
    assert item.publisher == "Wikipédia"
    assert item.type_hint is OpportunityType.ANNIVERSARY
    assert "28e anniversaire de la naissance" in item.summary


def test_entity_anniversary_needs_an_exact_date_and_a_source(
    api: ApiClient, ctx: CollectContext
) -> None:
    from veilleur.domain.models import Entity

    football = ctx.themes[0]
    unsourced = Entity(
        id=99,
        theme_id=football.id,
        type="club",
        name="Club sans source",
        metadata={"founded": "1926-12-12"},
    )
    year_only = Entity(
        id=98,
        theme_id=football.id,
        type="club",
        name="Club sans jour",
        metadata={"founded": "1926", "source_url": "https://example.org/club"},
    )
    founded = Entity(
        id=97,
        theme_id=football.id,
        type="club",
        name="Club centenaire",
        metadata={"founded": "1926-12-12", "source_url": "https://example.org/club"},
    )
    local = CollectContext(ctx.themes, {football.id: [unsourced, year_only, founded]}, NOW)
    result = EntityAnniversaryCollector().collect(
        source(kind="entity_anniversaries", params={"lookahead_days": 14}), local
    )
    [item] = result.items
    assert item.title == "Club centenaire fête ses 100 ans d'existence"
    assert item.popularity == 1.0
    assert item.publisher == "example.org"


# ─── TheSportsDB ───


def tsdb_web(routes: dict[str, httpx.Response]) -> FakeWeb:
    web = FakeWeb()
    web.routes.update(routes)
    return web


def test_thesportsdb_matches_become_dated_scheduled_events(ctx: CollectContext) -> None:
    web = tsdb_web(
        {
            f"{TSDB}/123/eventsday.php?d=2026-12-07&l=4334": json_response({"events": None}),
            f"{TSDB}/123/eventsday.php?d=2026-12-08&l=4334": json_response(
                {"events": [tsdb_event("42", "Paris SG", "Marseille", "2026-12-08")]}
            ),
        }
    )
    collector = TheSportsDbCollector(make_fetcher(web))
    result = collector.collect(
        source(kind="thesportsdb", url=TSDB, params={"leagues": [4334], "days_ahead": 1}), ctx
    )
    assert result.errors == []
    [item] = result.items
    assert item.title == "Paris SG – Marseille (French Ligue 1)"
    assert item.event_date == date(2026, 12, 8)
    assert item.type_hint is OpportunityType.SCHEDULED_EVENT
    assert item.url == "https://www.thesportsdb.com/event/42"
    assert "20:00 UTC" in item.summary
    assert "Parc des Princes" in item.summary


def test_thesportsdb_stops_at_first_quota_error_and_hides_the_key(ctx: CollectContext) -> None:
    secret = "premium-key-123456"
    url = f"{TSDB}/{secret}/eventsday.php?d=2026-12-07&l=4334"
    web = tsdb_web({url: httpx.Response(429)})
    result = TheSportsDbCollector(make_fetcher(web), api_key=secret).collect(
        source(kind="thesportsdb", url=TSDB, params={"leagues": [4334, 4480], "days_ahead": 5}),
        ctx,
    )
    assert len(web.fetched()) == 1  # pas 12 requêtes vouées à l'échec
    assert result.skipped is not None
    assert "quota" in result.skipped
    assert secret not in json.dumps(result.errors)


def test_thesportsdb_unexpected_payload_is_rejected_not_guessed(ctx: CollectContext) -> None:
    web = tsdb_web(
        {
            f"{TSDB}/123/eventsday.php?d=2026-12-07&l=4334": json_response(
                {"events": [{"idEvent": "1", "dateEvent": "pas une date"}]}
            )
        }
    )
    result = TheSportsDbCollector(make_fetcher(web)).collect(
        source(kind="thesportsdb", url=TSDB, params={"leagues": [4334], "days_ahead": 0}), ctx
    )
    assert result.items == []
    assert "réponse inattendue" in result.errors[0]


def test_invalid_params_are_reported(ctx: CollectContext) -> None:
    result = TheSportsDbCollector(make_fetcher(FakeWeb())).collect(
        source(kind="thesportsdb", url=TSDB, params={"leagues": [], "typo": 1}), ctx
    )
    assert result.items == []
    assert "params invalides" in result.errors[0]


# ─── football-data.org ───


def test_football_data_without_key_is_skipped_without_any_request(ctx: CollectContext) -> None:
    web = FakeWeb()
    result = FootballDataCollector(make_fetcher(web)).collect(
        source(kind="football_data", url=FD, params={"competitions": ["FL1"]}), ctx
    )
    assert result.skipped is not None
    assert "FOOTBALL_DATA_API_KEY" in result.skipped
    assert web.requests == []


def test_football_data_sends_token_and_keeps_upcoming_matches(ctx: CollectContext) -> None:
    url = f"{FD}/competitions/FL1/matches?dateFrom=2026-12-07&dateTo=2026-12-14"
    match = {
        "id": 7,
        "utcDate": "2026-12-13T19:45:00Z",
        "matchday": 15,
        "homeTeam": {"name": "Paris Saint-Germain FC", "shortName": "PSG"},
        "awayTeam": {"name": "Olympique de Marseille", "shortName": "Marseille"},
        "competition": {"name": "Ligue 1"},
    }
    web = FakeWeb()
    web.routes[url] = json_response(
        {"matches": [{**match, "status": "TIMED"}, {**match, "id": 8, "status": "POSTPONED"}]}
    )
    result = FootballDataCollector(make_fetcher(web), api_key="fd-token").collect(
        source(kind="football_data", url=FD, params={"competitions": ["FL1"]}), ctx
    )
    [item] = result.items
    assert item.title == "PSG – Marseille (Ligue 1)"
    assert item.event_date == date(2026, 12, 13)
    sent = next(r for r in web.requests if r.url.path.endswith("/matches"))
    assert sent.headers["X-Auth-Token"] == "fd-token"


# ─── Tendances Wikipédia ───


def wiki_top(articles: list[tuple[str, int, int]]) -> httpx.Response:
    return json_response(
        {"items": [{"articles": [{"article": a, "views": v, "rank": r} for a, v, r in articles]}]}
    )


def test_wikipedia_trends_keep_only_tracked_entities(ctx: CollectContext) -> None:
    web = FakeWeb()
    web.routes[f"{WIKI}/fr.wikipedia/all-access/2026/12/06"] = httpx.Response(404)
    web.routes[f"{WIKI}/fr.wikipedia/all-access/2026/12/05"] = wiki_top(
        [
            ("Wikipédia:Accueil_principal", 400000, 1),
            ("Kylian_Mbappé", 85000, 12),
            ("Étienne_Daho", 79000, 13),
        ]
    )
    result = WikipediaTopCollector(make_fetcher(web)).collect(
        source(kind="wikipedia_top", url=WIKI, themes=["*"]), ctx
    )
    assert result.errors == []  # J-1 pas encore publié : ce n'est pas une erreur
    [item] = result.items
    assert item.title == "Kylian Mbappé parmi les pages Wikipédia les plus consultées"
    assert item.type_hint is OpportunityType.TREND
    assert "85000 consultations le 05/12/2026" in item.summary
    assert item.popularity == pytest.approx(0.989)
    assert "pageviews.wmcloud.org" in item.url
    assert "start=2026-12-05" in item.url


# ─── Politique robots : signaux de contenu ───


def test_content_signals_are_parsed_restrictively() -> None:
    text = "User-agent: *\nAllow: /\nContent-Signal: ai-train=yes, search=yes, ai-input=yes\n"
    assert parse_content_signals(text) == {"ai-train": "yes", "search": "yes", "ai-input": "yes"}
    both = "Content-Signal: ai-input=no\nContent-Signal: ai-input=yes\n"
    assert parse_content_signals(both)["ai-input"] == "no"


@pytest.mark.parametrize(
    ("signal", "allowed"),
    [("ai-input=yes", True), ("ai-input=no", False), ("search=yes", False)],
)
def test_explicit_ai_input_signal_beats_training_bot_block(
    ctx: CollectContext, signal: str, allowed: bool
) -> None:
    web = FakeWeb()
    web.robots["www.thesportsdb.com"] = httpx.Response(
        200,
        text=(
            f"User-agent: *\nAllow: /\nContent-Signal: {signal}\n\n"
            "User-agent: GPTBot\nDisallow: /\n"
        ),
    )
    web.routes[f"{TSDB}/123/eventsday.php?d=2026-12-07&l=4334"] = json_response({"events": None})
    result = TheSportsDbCollector(make_fetcher(web)).collect(
        source(kind="thesportsdb", url=TSDB, params={"leagues": [4334], "days_ahead": 0}), ctx
    )
    assert (result.denied == []) is allowed


# ─── De bout en bout : date d'événement et journée thématique ───


def test_structured_items_flow_to_dated_opportunities(api: ApiClient, tmp_path: Path) -> None:
    config_dir = write_calendar(tmp_path, [calendar_event()])
    web = FakeWeb()
    web.routes[f"{TSDB}/123/eventsday.php?d=2026-12-07&l=4334"] = json_response(
        {"events": [tsdb_event("42", "Paris SG", "Marseille", "2026-12-07")]}
    )
    web.routes[f"{TSDB}/123/eventsday.php?d=2026-12-08&l=4334"] = json_response(
        {"events": [tsdb_event("43", "Lyon", "Monaco", "2026-12-08")]}
    )
    fetcher = make_fetcher(web)
    registry = CollectorRegistry([CalendarCollector(config_dir), TheSportsDbCollector(fetcher)])
    sources = SourcesFile.model_validate(
        {
            "version": 1,
            "sources": [
                {
                    "id": "cal",
                    "name": "Calendrier",
                    "kind": "calendar",
                    "themes": ["*"],
                    "reliability": 0.95,
                },
                {
                    "id": "tsdb",
                    "name": "TheSportsDB",
                    "kind": "thesportsdb",
                    "url": TSDB,
                    "themes": ["football"],
                    "reliability": 0.85,
                    "params": {"leagues": [4334], "days_ahead": 1},
                },
            ],
        }
    )
    report = Pipeline(api, sources, pipeline_config(), registry, clock=lambda: NOW).run_once()
    assert report.errors == []
    stored = {o.title: o for o in api.list_opportunities()}

    match = stored["Paris SG – Marseille (French Ligue 1)"]
    assert match.type is OpportunityType.SCHEDULED_EVENT
    assert match.event_date == date(2026, 12, 7)
    later = stored["Lyon – Monaco (French Ligue 1)"]
    assert later.score.freshness < match.score.freshness  # plus lointain, moins urgent
    assert "événement dans 1 j" in later.score.explanation

    day = stored["Journée mondiale du football"]
    assert day.type is OpportunityType.HIGHLIGHT_DAY  # sans entité, mais thème actif
    assert day.entity_ids == []
    assert day.event_date == date(2026, 12, 15)
    assert str(day.sources[0].url) == "https://www.un.org/en/observances/football-day"


def test_rss_and_unknown_kinds_still_need_a_url() -> None:
    with pytest.raises(ValueError, match="url"):
        source(kind="rss")
    source(kind="calendar")  # fichier local : pas d'URL


def test_birthday_of_a_tracked_player_becomes_an_anniversary_opportunity(
    api: ApiClient,
) -> None:
    # À J-2 de son anniversaire, la naissance de Mbappé (date et source en base) devient
    # une opportunité datée, typée « anniversaire » et sourcée : sans ligne de code dédiée.
    registry = CollectorRegistry([EntityAnniversaryCollector()])
    sources = SourcesFile.model_validate(
        {
            "version": 1,
            "sources": [
                {
                    "id": "anniv",
                    "name": "Anniversaires",
                    "kind": "entity_anniversaries",
                    "themes": ["*"],
                    "reliability": 0.9,
                }
            ],
        }
    )
    two_days_before = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    report = Pipeline(
        api, sources, pipeline_config(), registry, clock=lambda: two_days_before
    ).run_once()
    assert report.errors == []
    [opportunity] = api.list_opportunities()
    assert opportunity.title == "Kylian Mbappé fête ses 28 ans"
    assert opportunity.type is OpportunityType.ANNIVERSARY
    assert opportunity.event_date == date(2026, 12, 20)
    assert str(opportunity.sources[0].url) == "https://fr.wikipedia.org/wiki/Kylian_Mbapp%C3%A9"
    assert "événement dans 2 j" in opportunity.score.explanation
