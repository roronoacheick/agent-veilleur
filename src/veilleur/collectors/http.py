"""Client HTTP « poli » partagé par tous les collectors.

user-agent identifiable, robots.txt (et refus des agents IA) vérifié avant chaque
requête, limitation de débit par domaine, requêtes conditionnelles (ETag /
Last-Modified) pour ne pas retélécharger un flux inchangé, taille de réponse bornée.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from veilleur.config.pipeline import CollectionConfig
from veilleur.security.rate_limiter import DomainRateLimiter
from veilleur.security.robots import RobotsPolicy, user_agent_token


class FetchDeniedError(Exception):
    """Collecte refusée par robots.txt ou par la politique de l'éditeur."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{url} : {reason}")
        self.url = url
        self.reason = reason


class FetchError(Exception):
    """Échec technique de récupération."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class FetchResult:
    url: str
    status: int
    content: bytes
    not_modified: bool = False


class PoliteFetcher:
    def __init__(
        self,
        user_agent: str,
        config: CollectionConfig,
        *,
        client: httpx.Client | None = None,
        rate_limiter: DomainRateLimiter | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._headers = {"User-Agent": user_agent}
        self._client = client or httpx.Client(timeout=config.timeout_s, follow_redirects=True)
        self._rate = rate_limiter or DomainRateLimiter()
        self._validators: dict[str, dict[str, str]] = {}
        self.robots = RobotsPolicy(
            self._fetch_robots,
            user_agent_token(user_agent),
            ai_user_agents=config.ai_user_agents,
            respect_ai_optout=config.respect_ai_optout,
            ttl_s=config.robots_ttl_hours * 3600,
            clock=clock,
        )

    def _fetch_robots(self, url: str) -> tuple[int, str]:
        try:
            response = self._client.get(url, headers=self._headers)
        except httpx.HTTPError:
            return 0, ""
        return response.status_code, response.text

    def get(
        self, url: str, *, per_minute: int = 30, headers: dict[str, str] | None = None
    ) -> FetchResult:
        decision = self.robots.check(url)
        if not decision.allowed:
            raise FetchDeniedError(url, decision.reason)

        self._rate.wait(urlsplit(url).netloc, per_minute)
        headers = {**self._headers, **(headers or {}), **self._validators.get(url, {})}
        try:
            with self._client.stream("GET", url, headers=headers) as response:
                if response.status_code == 304:
                    return FetchResult(url, 304, b"", not_modified=True)
                if response.status_code >= 400:
                    raise FetchError(
                        f"HTTP {response.status_code} pour {url}", response.status_code
                    )
                content = self._read_capped(response)
        except httpx.HTTPError as exc:
            raise FetchError(f"{type(exc).__name__} pour {url}") from exc

        validators = {}
        if etag := response.headers.get("ETag"):
            validators["If-None-Match"] = etag
        if modified := response.headers.get("Last-Modified"):
            validators["If-Modified-Since"] = modified
        self._validators[url] = validators
        return FetchResult(url, response.status_code, content)

    def _read_capped(self, response: httpx.Response) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            limit = self._config.max_response_bytes
            if size > limit:
                raise FetchError(f"réponse trop volumineuse (> {limit} octets)")
            chunks.append(chunk)
        return b"".join(chunks)

    def close(self) -> None:
        self._client.close()
