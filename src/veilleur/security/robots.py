"""Respect de robots.txt (RFC 9309), y compris les refus explicites visant les agents IA.

- 2xx : les règles sont appliquées à notre user-agent.
- 4xx : pas de robots.txt exploitable, l'accès est autorisé (RFC 9309 §2.3.1.3).
- 5xx ou erreur réseau : on considère tout interdit (RFC 9309 §2.3.1.4).
- Option ``respect_ai_optout`` : si le fichier nomme explicitement un agent IA connu
  (GPTBot, ClaudeBot, Claude-User...) et lui interdit le chemin, on s'abstient aussi.
- Signaux de contenu (``Content-Signal: ai-input=..``, contentsignals.org) : l'éditeur
  dit explicitement si son contenu peut alimenter une IA. ``ai-input=no`` interdit ;
  ``ai-input=yes`` est une permission explicite qui l'emporte sur le refus déduit
  d'un blocage de robots d'ENTRAÎNEMENT (ex. GPTBot bloqué, mais ai-train≠ai-input).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

# (status_code, texte) ; status 0 = erreur réseau
RobotsFetcher = Callable[[str], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class RobotsDecision:
    allowed: bool
    reason: str


class RobotsPolicy:
    def __init__(
        self,
        fetch: RobotsFetcher,
        user_agent_token: str,
        *,
        ai_user_agents: Sequence[str] = (),
        respect_ai_optout: bool = True,
        ttl_s: float = 24 * 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._token = user_agent_token
        self._ai_agents = tuple(ai_user_agents)
        self._respect_ai_optout = respect_ai_optout
        self._ttl_s = ttl_s
        self._clock = clock
        self._cache: dict[str, tuple[float, RobotFileParser | bool, dict[str, str]]] = {}
        self._lock = threading.Lock()

    def _rules_for(self, origin: str) -> tuple[RobotFileParser | bool, dict[str, str]]:
        """Parser (ou ``True`` tout autorisé / ``False`` tout interdit) et signaux de contenu."""
        now = self._clock()
        with self._lock:
            cached = self._cache.get(origin)
            if cached and cached[0] > now:
                return cached[1], cached[2]
        status, text = self._fetch(f"{origin}/robots.txt")
        rules: RobotFileParser | bool
        signals: dict[str, str] = {}
        if 200 <= status < 300:
            parser = RobotFileParser()
            parser.parse(text.splitlines())
            rules = parser
            signals = parse_content_signals(text)
        else:
            rules = 400 <= status < 500
        with self._lock:
            self._cache[origin] = (now + self._ttl_s, rules, signals)
        return rules, signals

    def check(self, url: str) -> RobotsDecision:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return RobotsDecision(False, "URL non HTTP(S)")
        rules, signals = self._rules_for(f"{parts.scheme}://{parts.netloc}")
        if rules is True:
            return RobotsDecision(True, "pas de robots.txt (4xx) : accès autorisé")
        if rules is False:
            return RobotsDecision(False, "robots.txt injoignable : accès refusé par prudence")

        if not rules.can_fetch(self._token, url):
            return RobotsDecision(False, f"robots.txt interdit ce chemin à {self._token}")
        if not self._respect_ai_optout:
            return RobotsDecision(True, "autorisé par robots.txt")
        ai_input = signals.get("ai-input")
        if ai_input == "no":
            return RobotsDecision(False, "l'éditeur refuse l'usage par des IA (ai-input=no)")
        if ai_input == "yes":
            return RobotsDecision(True, "autorisé par robots.txt (ai-input=yes explicite)")
        named = _explicitly_named_agents(rules)
        for agent in self._ai_agents:
            if agent.casefold() in named and not rules.can_fetch(agent, url):
                return RobotsDecision(False, f"l'éditeur refuse les agents IA ({agent})")
        return RobotsDecision(True, "autorisé par robots.txt")


def parse_content_signals(text: str) -> dict[str, str]:
    """``Content-Signal: search=yes, ai-input=yes, ai-train=no`` → dictionnaire.

    En cas de valeurs contradictoires, la plus restrictive (``no``) l'emporte.
    """
    signals: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        if key.strip().casefold() != "content-signal":
            continue
        for pair in value.split(","):
            name, _, flag = pair.partition("=")
            name, flag = name.strip().casefold(), flag.strip().casefold()
            if name and flag in {"yes", "no"} and signals.get(name) != "no":
                signals[name] = flag
    return signals


def _explicitly_named_agents(parser: RobotFileParser) -> set[str]:
    entries = getattr(parser, "entries", [])
    return {ua.casefold() for entry in entries for ua in getattr(entry, "useragents", [])}


def user_agent_token(user_agent: str) -> str:
    """``AgentVeilleur/0.1 (+url)`` → ``AgentVeilleur`` (jeton utilisé dans robots.txt)."""
    return user_agent.split("/", 1)[0].split()[0]
