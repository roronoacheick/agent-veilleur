from __future__ import annotations

import httpx

from tests.helpers import AI_OPTOUT, FOOTBALL_FR, NOW, FakeWeb, fixture, make_fetcher
from veilleur.collectors import CollectContext, RssCollector
from veilleur.config import SourceConfig
from veilleur.domain import Entity, Theme

FOOT = Theme(id=1, slug="football", name="Football", active=True)
ENTITIES = {
    1: [
        Entity(id=1, theme_id=1, type="player", name="Kylian Mbappé"),
        Entity(id=2, theme_id=1, type="club", name="Paris Saint-Germain"),
    ]
}
CTX = CollectContext(themes=[FOOT], entities_by_theme=ENTITIES, now=NOW)


def rss_source(url: str = FOOTBALL_FR) -> SourceConfig:
    return SourceConfig(
        id="foot-fr", name="Foot FR", kind="rss", url=url, themes=("football",), reliability=0.9
    )


def test_parses_items_with_dates_and_categories() -> None:
    web = FakeWeb()
    result = RssCollector(make_fetcher(web)).collect(rss_source(), CTX)
    assert len(result.items) == 8
    first = result.items[0]
    assert first.title.startswith("Classique PSG")
    assert first.published_at is not None
    assert first.published_at.tzinfo is not None
    assert first.categories == ("Foot, Ligue 1",)
    assert first.publisher == "Foot FR"
    assert sum(i.published_at is None for i in result.items) == 1


def test_identifiable_user_agent_and_robots_checked_first() -> None:
    web = FakeWeb()
    RssCollector(make_fetcher(web)).collect(rss_source(), CTX)
    assert web.requests[0].url.path == "/robots.txt"
    assert all(r.headers["user-agent"].startswith("AgentVeilleur/") for r in web.requests)


def test_source_refusing_ai_agents_is_never_fetched() -> None:
    web = FakeWeb()
    web.robots["foot.example.org"] = httpx.Response(200, text=AI_OPTOUT)
    result = RssCollector(make_fetcher(web)).collect(rss_source(), CTX)
    assert result.items == []
    assert result.denied
    assert "agents IA" in result.denied[0][1]
    assert web.fetched() == []


def test_conditional_get_skips_unchanged_feed() -> None:
    web = FakeWeb()
    web.routes[FOOTBALL_FR] = httpx.Response(
        200, content=fixture("football_fr.xml"), headers={"ETag": '"v1"'}
    )
    collector = RssCollector(make_fetcher(web))
    collector.collect(rss_source(), CTX)

    web.routes[FOOTBALL_FR] = httpx.Response(304)
    second = collector.collect(rss_source(), CTX)
    assert second.items == []
    assert second.not_modified == 1
    assert web.requests[-1].headers["if-none-match"] == '"v1"'


def test_http_errors_are_reported_not_raised() -> None:
    web = FakeWeb()
    web.routes[FOOTBALL_FR] = httpx.Response(500)
    result = RssCollector(make_fetcher(web)).collect(rss_source(), CTX)
    assert result.items == []
    assert "HTTP 500" in result.errors[0]


def test_search_source_queries_each_tracked_entity() -> None:
    web = FakeWeb()
    template = "https://search.example.com/rss?q={query}"
    for name in ("Kylian+Mbapp%C3%A9", "Paris+Saint-Germain"):
        web.routes[f"https://search.example.com/rss?q=%22{name}%22"] = httpx.Response(
            200, content=fixture("aggregator_search.xml")
        )
    source = SourceConfig(
        id="search",
        name="Recherche",
        kind="rss_search",
        url_template=template,
        themes=("*",),
        reliability=0.6,
    )
    result = RssCollector(make_fetcher(web)).collect(source, CTX)
    assert len(web.fetched()) == 2
    assert {i.query_entity_id for i in result.items} == {1, 2}
    item = result.items[0]
    assert item.publisher == "Journal Exemple"
    assert item.title == "Kylian Mbappé élu joueur du mois"
