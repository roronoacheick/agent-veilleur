"""Collecte responsable : robots.txt, refus des agents IA, limitation de débit."""

from __future__ import annotations

import pytest

from veilleur.security import DomainRateLimiter, RobotsPolicy, user_agent_token

AI = ("GPTBot", "ClaudeBot", "Claude-User")


def policy(status: int, text: str = "", **kwargs: object) -> tuple[RobotsPolicy, list[str]]:
    calls: list[str] = []

    def fetch(url: str) -> tuple[int, str]:
        calls.append(url)
        return status, text

    return RobotsPolicy(fetch, "AgentVeilleur", ai_user_agents=AI, **kwargs), calls  # type: ignore[arg-type]


def test_user_agent_token() -> None:
    assert user_agent_token("AgentVeilleur/0.1 (+https://x)") == "AgentVeilleur"


def test_allowed_path() -> None:
    robots, _ = policy(200, "User-agent: *\nDisallow: /private/\n")
    assert robots.check("https://ex.org/rss").allowed
    assert not robots.check("https://ex.org/private/feed").allowed


def test_explicit_block_of_our_agent() -> None:
    robots, _ = policy(200, "User-agent: AgentVeilleur\nDisallow: /\n")
    decision = robots.check("https://ex.org/rss")
    assert not decision.allowed
    assert "AgentVeilleur" in decision.reason


def test_global_disallow_like_google_news() -> None:
    robots, _ = policy(200, "User-agent: *\nDisallow: /\nAllow: /topics/\n")
    assert not robots.check("https://news.ex.com/rss/search?q=psg").allowed


RMC_LIKE = (
    "User-agent: *\n\n"
    "User-agent: Claude-User\nUser-agent: ChatGPT-User\nDisallow: /\n\n"
    "User-agent: GPTBot\nDisallow: /\n"
)


def test_ai_optout_is_respected() -> None:
    robots, _ = policy(200, RMC_LIKE)
    decision = robots.check("https://sport.ex.com/rss/football/")
    assert not decision.allowed
    assert "agents IA" in decision.reason


def test_ai_optout_can_be_disabled_by_config() -> None:
    robots, _ = policy(200, RMC_LIKE, respect_ai_optout=False)
    assert robots.check("https://sport.ex.com/rss/football/").allowed


def test_generic_rules_are_not_mistaken_for_ai_optout() -> None:
    robots, _ = policy(200, "User-agent: *\nDisallow: /cgi-bin\n")
    assert robots.check("https://feeds.ex.co.uk/sport/rss.xml").allowed


@pytest.mark.parametrize(
    ("status", "allowed"), [(404, True), (403, True), (503, False), (0, False)]
)
def test_missing_or_unreachable_robots(status: int, allowed: bool) -> None:
    robots, _ = policy(status)
    assert robots.check("https://ex.org/rss").allowed is allowed


def test_robots_is_cached_per_origin() -> None:
    robots, calls = policy(200, "User-agent: *\nDisallow:\n")
    for path in ("/a", "/b", "/c"):
        robots.check(f"https://ex.org{path}")
    robots.check("https://other.org/a")
    assert calls == ["https://ex.org/robots.txt", "https://other.org/robots.txt"]


def test_rate_limiter_spaces_requests_per_domain() -> None:
    now = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = DomainRateLimiter(clock=lambda: now[0], sleep=sleep)
    limiter.wait("a.org", per_minute=30)  # immédiat
    limiter.wait("b.org", per_minute=30)  # autre domaine : immédiat
    limiter.wait("a.org", per_minute=30)  # doit attendre 2 s
    assert slept == [2.0]
