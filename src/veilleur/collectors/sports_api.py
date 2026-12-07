"""Calendriers de matchs via des API sportives publiques (données structurées).

- ``thesportsdb``  : TheSportsDB, clé de test publique ``123`` (3 matchs par jour et
  par ligue en offre gratuite) ou clé premium via ``THESPORTSDB_API_KEY`` ;
- ``football_data``: football-data.org, clé gratuite obligatoire via
  ``FOOTBALL_DATA_API_KEY`` ; sans clé, la source est ignorée et le journal le dit.

Le match devient une opportunité de type ``scheduled_event`` avec sa vraie date
(``event_date``) : un fait de la source, jamais une estimation.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import ClassVar

from pydantic import Field, ValidationError

from veilleur.collectors.base import CollectContext, CollectResult
from veilleur.collectors.http import PoliteFetcher
from veilleur.collectors.structured import ApiPayload, JsonApiCollector, Params, load_params
from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.models import OpportunityType

_PUBLIC_TEST_KEY = "123"


def _collected_at(ctx: CollectContext) -> datetime:
    """Date de collecte : un calendrier n'a pas de date de publication."""
    return ctx.now.astimezone(UTC).replace(microsecond=0)


def _match_item(
    source: SourceConfig,
    ctx: CollectContext,
    *,
    url: str,
    home: str,
    away: str,
    competition: str,
    kickoff: datetime | None,
    day: date,
    venue: str | None = None,
    round_: str | None = None,
) -> RawItem:
    when = f"le {day:%d/%m/%Y}" + (f" à {kickoff:%H:%M} UTC" if kickoff else "")
    details = [f"Match de {competition} prévu {when}"]
    if round_:
        details.append(f"journée {round_}")
    if venue:
        details.append(f"au stade {venue}")
    return RawItem(
        source_id=source.id,
        publisher=source.name,
        url=url,
        title=f"{home} – {away} ({competition})",
        summary=", ".join(details) + ".",
        published_at=_collected_at(ctx),
        language=source.language,
        reliability=source.reliability,
        theme_slugs=tuple(t.slug for t in ctx.themes_for(source)),
        categories=(home, away, competition),
        event_date=day,
        type_hint=OpportunityType.SCHEDULED_EVENT,
    )


# ─── TheSportsDB ─────────────────────────────────────────────────


class TheSportsDbParams(Params):
    leagues: list[int] = Field(min_length=1, max_length=20)  # ex. 4334 = Ligue 1
    days_ahead: int = Field(default=7, ge=0, le=14)


class TsdbEvent(ApiPayload):
    idEvent: str  # noqa: N815 (nom imposé par l'API)
    strHomeTeam: str  # noqa: N815
    strAwayTeam: str  # noqa: N815
    strLeague: str  # noqa: N815
    dateEvent: date  # noqa: N815
    strTime: time | None = None  # noqa: N815
    strVenue: str | None = None  # noqa: N815
    intRound: str | None = None  # noqa: N815


class TsdbDay(ApiPayload):
    events: list[TsdbEvent] | None = None


class TheSportsDbCollector(JsonApiCollector):
    kinds: ClassVar[frozenset[str]] = frozenset({"thesportsdb"})

    def __init__(self, fetcher: PoliteFetcher, api_key: str | None = None) -> None:
        super().__init__(fetcher)
        self._key = api_key or _PUBLIC_TEST_KEY

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        params = load_params(TheSportsDbParams, source, result)
        if params is None or source.url is None:
            if source.url is None:
                result.errors.append(f"source {source.id} : 'url' de l'API manquante")
            return result
        base = str(source.url).rstrip("/")
        today = ctx.now.date()
        seen: set[str] = set()
        for league in params.leagues:
            for offset in range(params.days_ahead + 1):
                day = today + timedelta(days=offset)
                path = f"/eventsday.php?d={day.isoformat()}&l={league}"
                data = self.get_json(
                    f"{base}/{self._key}{path}", source, result, display_url=f"{base}/***{path}"
                )
                if self.must_stop(result):
                    return result
                if data is None:
                    continue
                try:
                    payload = TsdbDay.model_validate(data)
                except ValidationError:
                    result.errors.append(f"réponse inattendue de TheSportsDB ({path})")
                    continue
                for event in payload.events or []:
                    if event.idEvent in seen:
                        continue
                    seen.add(event.idEvent)
                    kickoff = (
                        datetime.combine(event.dateEvent, event.strTime, tzinfo=UTC)
                        if event.strTime
                        else None
                    )
                    result.items.append(
                        _match_item(
                            source,
                            ctx,
                            url=f"https://www.thesportsdb.com/event/{event.idEvent}",
                            home=event.strHomeTeam,
                            away=event.strAwayTeam,
                            competition=event.strLeague,
                            kickoff=kickoff,
                            day=event.dateEvent,
                            venue=event.strVenue,
                            round_=event.intRound,
                        )
                    )
        return result


# ─── football-data.org ───────────────────────────────────────────


class FootballDataParams(Params):
    competitions: list[str] = Field(min_length=1, max_length=20)  # ex. FL1, PL, CL
    days_ahead: int = Field(default=7, ge=0, le=10)  # l'API limite la plage à 10 jours


class FdTeam(ApiPayload):
    name: str
    shortName: str | None = None  # noqa: N815


class FdCompetition(ApiPayload):
    name: str


class FdMatch(ApiPayload):
    id: int
    utcDate: datetime  # noqa: N815
    status: str
    matchday: int | None = None
    homeTeam: FdTeam  # noqa: N815
    awayTeam: FdTeam  # noqa: N815
    competition: FdCompetition


class FdMatches(ApiPayload):
    matches: list[FdMatch] = Field(default_factory=list)


_UPCOMING = {"SCHEDULED", "TIMED"}


class FootballDataCollector(JsonApiCollector):
    kinds: ClassVar[frozenset[str]] = frozenset({"football_data"})

    def __init__(self, fetcher: PoliteFetcher, api_key: str | None = None) -> None:
        super().__init__(fetcher)
        self._key = api_key

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        if not self._key:
            result.skipped = "clé FOOTBALL_DATA_API_KEY absente (gratuite sur football-data.org)"
            return result
        params = load_params(FootballDataParams, source, result)
        if params is None or source.url is None:
            if source.url is None:
                result.errors.append(f"source {source.id} : 'url' de l'API manquante")
            return result
        base = str(source.url).rstrip("/")
        today = ctx.now.date()
        until = today + timedelta(days=params.days_ahead)
        for code in params.competitions:
            url = f"{base}/competitions/{code}/matches?dateFrom={today}&dateTo={until}"
            data = self.get_json(url, source, result, headers={"X-Auth-Token": self._key})
            if self.must_stop(result):
                return result
            if data is None:
                continue
            try:
                payload = FdMatches.model_validate(data)
            except ValidationError:
                result.errors.append(f"réponse inattendue de football-data.org ({code})")
                continue
            for match in payload.matches:
                if match.status not in _UPCOMING:
                    continue
                kickoff = match.utcDate.astimezone(UTC)
                result.items.append(
                    _match_item(
                        source,
                        ctx,
                        url=f"{base}/matches/{match.id}",
                        home=match.homeTeam.shortName or match.homeTeam.name,
                        away=match.awayTeam.shortName or match.awayTeam.name,
                        competition=match.competition.name,
                        kickoff=kickoff,
                        day=kickoff.date(),
                        round_=str(match.matchday) if match.matchday else None,
                    )
                )
        return result
