"""Outils de test : faux web (flux RSS + robots.txt) et configuration de pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from veilleur.collectors import CollectorRegistry, PoliteFetcher, RssCollector
from veilleur.config import PipelineConfig, SourcesFile, load_pipeline_config
from veilleur.security import DomainRateLimiter

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
USER_AGENT = "AgentVeilleur/0.1 (+https://github.com/roronoacheick/agent-veilleur)"

FOOTBALL_FR = "https://foot.example.org/rss/football.xml"
FOOTBALL_OTHER = "https://sport.example.net/rss.xml"
BASKET_FR = "https://basket.example.org/rss.xml"
RUGBY_FR = "https://rugby.example.org/rss.xml"

ALLOW_ALL = "User-agent: *\nDisallow:\n"
AI_OPTOUT = (
    "User-agent: *\nDisallow: /private/\n\nUser-agent: ClaudeBot\nUser-agent: GPTBot\nDisallow: /\n"
)


def fixture(name: str) -> bytes:
    return (FIXTURES / "rss" / name).read_bytes()


class FakeWeb:
    """Serveur web simulé : routes exactes, robots.txt par hôte, journal des requêtes."""

    def __init__(self) -> None:
        self.routes: dict[str, httpx.Response] = {
            FOOTBALL_FR: httpx.Response(200, content=fixture("football_fr.xml")),
            FOOTBALL_OTHER: httpx.Response(200, content=fixture("football_other.xml")),
            BASKET_FR: httpx.Response(200, content=fixture("basket_fr.xml")),
            RUGBY_FR: httpx.Response(200, content=fixture("rugby_fr.xml")),
        }
        self.robots: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return self.robots.get(request.url.host, httpx.Response(404))
        route = self.routes.get(url)
        if route is None:
            return httpx.Response(404)
        return httpx.Response(route.status_code, content=route.content, headers=route.headers)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def fetched(self, path_suffix: str = "") -> list[str]:
        return [
            str(r.url)
            for r in self.requests
            if r.url.path != "/robots.txt" and str(r.url).endswith(path_suffix)
        ]


def pipeline_config() -> PipelineConfig:
    return load_pipeline_config(ROOT / "config" / "pipeline.yaml")


def make_fetcher(web: FakeWeb, config: PipelineConfig | None = None) -> PoliteFetcher:
    config = config or pipeline_config()
    return PoliteFetcher(
        USER_AGENT,
        config.collection,
        client=web.client(),
        rate_limiter=DomainRateLimiter(sleep=lambda _: None),
    )


def make_registry(fetcher: PoliteFetcher) -> CollectorRegistry:
    return CollectorRegistry([RssCollector(fetcher)])


def test_sources() -> SourcesFile:
    return SourcesFile.model_validate(
        {
            "version": 1,
            "sources": [
                {
                    "id": "foot-fr",
                    "name": "Foot FR",
                    "kind": "rss",
                    "url": FOOTBALL_FR,
                    "themes": ["football"],
                    "reliability": 0.9,
                },
                {
                    "id": "foot-other",
                    "name": "Sport Example",
                    "kind": "rss",
                    "url": FOOTBALL_OTHER,
                    "themes": ["football"],
                    "reliability": 0.7,
                },
                {
                    "id": "basket-fr",
                    "name": "Basket FR",
                    "kind": "rss",
                    "url": BASKET_FR,
                    "themes": ["basketball"],
                    "reliability": 0.9,
                },
                {
                    "id": "rugby-fr",
                    "name": "Rugby FR",
                    "kind": "rss",
                    "url": RUGBY_FR,
                    "themes": ["rugby"],
                    "reliability": 0.9,
                },
            ],
        }
    )


test_sources.__test__ = False  # type: ignore[attr-defined]  # pas un test pytest
