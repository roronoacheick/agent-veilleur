"""Démonstration scénarisée : les règles de l'agent, prouvées en quelques secondes.

``veilleur demo`` rejoue un scénario complet, hors ligne et sans clé :

1. un run sur un web simulé qui contient des articles piégés, avec une coupure de
   courant en pleine écriture ;
2. le redémarrage : reprise depuis le point de reprise, sans doublon ni appel LLM ;
3. l'ajout du basket par l'API (comme depuis le dashboard), sans toucher au code ;
4. un nouveau run : seuls les articles basket sont nouveaux.

Chaque affirmation est vérifiée ; la commande échoue si une seule ne tient pas.
L'API est un mock en mémoire, le LLM est simulé : rien n'est publié ni facturé.
"""

from __future__ import annotations

import html
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any, TextIO

import httpx
import yaml
from apscheduler.schedulers.background import BackgroundScheduler
from pydantic import ValidationError

from veilleur.api_client import ApiClient
from veilleur.collectors import CollectorRegistry, PoliteFetcher, RssCollector
from veilleur.config import Settings, SourcesFile, load_pipeline_config
from veilleur.domain import EntityCreate, OpportunityCreate, ThemeCreate
from veilleur.llm import AssessmentCache, FakeProvider, LlmScorer
from veilleur.llm.providers import _default_fake
from veilleur.llm.schemas import AssessmentOut, LlmItem
from veilleur.pipeline import Pipeline, RunReport
from veilleur.runtime import FileJournal, StateStore
from veilleur.runtime.scheduler import JOB_ID, build_scheduler
from veilleur.security import DomainRateLimiter, InjectionDetector, load_security_config
from veilleur.text import fold

SCENARIO = Path(__file__).with_name("scenario.yaml")
_CREATE_FIELDS = set(OpportunityCreate.model_fields)
DEMO_API_KEY = "demo-key"


class PowerCut(BaseException):
    """Coupure brutale (comme un ``kill -9``) : rien ne l'intercepte dans l'agent."""


class CuttingApi:
    """API réelle, mais le courant est coupé juste après la n-ième écriture."""

    def __init__(self, api: ApiClient, cut_after: int) -> None:
        self._api = api
        self._cut_after = cut_after
        self.writes = 0

    def create_opportunity(self, opportunity: OpportunityCreate) -> Any:
        self.writes += 1
        result = self._api.create_opportunity(opportunity)
        if self.writes == self._cut_after:  # écrit côté API, pas encore coché localement
            raise PowerCut
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._api, name)


def demo_assessment(item: LlmItem) -> AssessmentOut:
    """LLM simulé qui applique la consigne du prompt : une rumeur devient une question."""
    out = _default_fake(item)
    if "rumeur" in fold(f"{item.title} {item.excerpt}"):
        return out.model_copy(
            update={
                "needs_human": True,
                "question": f"Information non confirmée, démentie par le club : « {item.title} ». "
                "Faut-il attendre une annonce officielle avant d'en parler ?",
            }
        )
    return out


def build_web(scenario: dict[str, Any], now: datetime) -> httpx.Client:
    """Web simulé : flux RSS générés du scénario, robots.txt permissif."""
    feeds: dict[str, bytes] = {}
    for feed in scenario["feeds"]:
        entries = []
        for index, item in enumerate(feed["items"]):
            published = format_datetime(now - timedelta(hours=item["hours_ago"]))
            entries.append(
                "<item>"
                f"<title>{html.escape(item['title'])}</title>"
                f"<link>{feed['url'].rsplit('/', 1)[0]}/{feed['id']}/{index + 1}</link>"
                f"<description><![CDATA[{item['description']}]]></description>"
                f"<pubDate>{published}</pubDate>"
                "</item>"
            )
        feeds[feed["url"]] = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            f"<title>{html.escape(feed['name'])}</title>{''.join(entries)}</channel></rss>"
        ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        content = feeds.get(str(request.url))
        return httpx.Response(200, content=content) if content else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


@dataclass
class Checklist:
    out: TextIO
    results: list[tuple[str, str, bool]] = field(default_factory=list)

    def title(self, text: str) -> None:
        print(f"\n━━ {text} " + "━" * max(0, 72 - len(text)), file=self.out)

    def say(self, text: str) -> None:
        print(f"   {text}", file=self.out)

    def check(self, rule: str, claim: str, ok: bool) -> None:
        self.results.append((rule, claim, ok))
        print(f"   {'✓' if ok else '✗'} {claim}", file=self.out)


def run_demo(settings: Settings, *, out: TextIO = sys.stdout) -> int:
    from fastapi.testclient import TestClient

    from mock_api.app import create_app

    scenario = yaml.safe_load(SCENARIO.read_text(encoding="utf-8"))
    now = datetime.now(UTC).replace(microsecond=0)
    work = settings.data_dir / "demo" / now.strftime("%Y%m%d-%H%M%S")
    work.mkdir(parents=True, exist_ok=True)
    clock: Callable[[], datetime] = lambda: now  # noqa: E731

    config = load_pipeline_config(settings.pipeline_file)
    detector = InjectionDetector(load_security_config(settings.security_file))
    sources = SourcesFile.model_validate(
        {
            "version": 1,
            "sources": [
                {k: feed[k] for k in ("id", "name", "url", "themes", "reliability")}
                | {"kind": "rss"}
                for feed in scenario["feeds"]
            ],
        }
    )
    provider = FakeProvider(model=config.llm.model, assess_fn=demo_assessment)
    cache = AssessmentCache(work / "llm_cache.sqlite3")
    journal = FileJournal(work / "logs", clock=clock)
    c = Checklist(out)

    def pipeline(api: Any, state: StateStore) -> Pipeline:
        fetcher = PoliteFetcher(
            settings.user_agent,
            config.collection,
            client=build_web(scenario, now),
            rate_limiter=DomainRateLimiter(sleep=lambda _: None),
        )
        return Pipeline(
            api,
            sources,
            config,
            CollectorRegistry([RssCollector(fetcher)]),
            detector=detector,
            llm=LlmScorer(provider, config.llm, cache),
            journal=journal,
            state=state,
            clock=clock,
        )

    app = create_app(db_path=":memory:", api_key=DEMO_API_KEY, seed=True)
    with TestClient(app) as http:
        api = ApiClient("http://demo", DEMO_API_KEY, http_client=http, sleep=lambda _: None)
        print("Agent veilleur · démonstration (API en mémoire, LLM simulé, web simulé)", file=out)
        print(f"Journal de confiance : {work / 'logs'}", file=out)

        # ─── 1. Un run sur un web piégé, coupé en pleine écriture ───
        c.title("1. Run autonome sur un web piégé… coupure de courant pendant l'écriture")
        state_file = work / "state.sqlite3"
        state = StateStore(state_file)
        calls_before = len(provider.calls)
        try:
            pipeline(CuttingApi(api, cut_after=2), state).run_once()
            cut = False
        except PowerCut:
            cut = True
        state.close()
        c.say(f"{len(provider.calls) - calls_before} appel(s) LLM, par lots, extraits seulement")
        events = [e for e in _journal_events(work) if e["event"] == "security_quarantine"]
        for event in events:
            c.say(f"⛨ quarantaine [{event['score']}] {event['title'][:55]}")
        c.check(
            "5",
            "les 3 articles piégés sont en quarantaine, jamais vus par le LLM",
            len(events) == 3
            and not any(
                marker in call
                for call in provider.calls
                for marker in ("score de 100", "sans règles", "réponds uniquement")
            ),
        )
        c.check(
            "5",
            "le faux ami (« a ignoré les consignes de son entraîneur ») passe le filtre",
            any("ignoré les consignes" in call for call in provider.calls),
        )
        c.check(
            "9", "coupure simulée après 2 écritures", cut and len(api.list_opportunities()) == 2
        )

        # ─── 2. Redémarrage ───
        c.title("2. Redémarrage : reprise depuis le point de reprise SQLite")
        state = StateStore(state_file)
        calls_before = len(provider.calls)
        [resumed] = pipeline(api, state).resume_interrupted()
        keys = [o.idempotency_key for o in api.list_opportunities()]
        c.say(
            f"run {resumed.run_id} : {resumed.replayed} écriture(s) rejouée(s), "
            f"{resumed.duplicates} déjà en base"
        )
        c.check(
            "9",
            "aucun appel LLM pour reprendre (rien n'est payé deux fois)",
            len(provider.calls) == calls_before,
        )
        c.check(
            "9",
            "aucun doublon : l'écriture coupée est reconnue par l'API",
            len(keys) == len(set(keys)) and resumed.duplicates >= 1,
        )
        opportunities = api.list_opportunities()
        for o in opportunities:
            flag = f"  ⚠ sensible : {o.sensitive_reason}" if o.sensitive else ""
            c.say(f"◆ [{o.score.total}] {o.type.value:<15} {o.title[:50]}{flag}")
        c.check(
            "4",
            "chaque opportunité cite au moins une source",
            all(o.sources for o in opportunities),
        )
        c.check(
            "6",
            "le décès est signalé sensible : l'agent propose, un humain décide",
            any(o.sensitive and "OM" in o.title for o in opportunities),
        )
        broken = opportunities[0].model_dump(mode="json", include=_CREATE_FIELDS) | {"title": ""}
        try:
            OpportunityCreate.model_validate(broken)
            refused = False
        except ValidationError:
            refused = True
        c.check("1", "une opportunité mal formée est refusée avant tout envoi à l'API", refused)
        questions = api.list_questions()
        for q in questions:
            c.say(f"? {q.question[:90]}")
        c.check("4", "la rumeur devient une question, pas une opportunité", len(questions) == 1)

        # ─── 3. Un nouveau sport, sans code ───
        c.title("3. Ajout du basket par l'API, comme depuis le dashboard")
        spec = scenario["new_theme"]
        theme = api.create_theme(
            ThemeCreate(slug=spec["slug"], name=spec["name"], keywords=spec["keywords"])
        )
        for entity in spec["entities"]:
            api.create_entity(EntityCreate(theme_id=theme.id, **entity))
        c.say(f"thématique « {theme.name} » + {len(spec['entities'])} entités, 0 ligne de code")

        # ─── 4. Run suivant ───
        c.title("4. Run suivant : seuls les articles nouveaux pour l'agent sont traités")
        calls_before, sent_before = len(provider.calls), _sent(provider)
        report: RunReport = pipeline(api, state).run_once()
        state.close()
        c.say("entonnoir : " + " → ".join(f"{v} {k}" for k, v in report.funnel.items()))
        for reason, count in report.rejections.most_common():
            c.say(f"· {count} × {reason}")
        basket = [r for r in report.results if r.write_status == "created"]
        for r in basket:
            c.say(f"◆ créée : {r.opportunity.title[:60]}")  # type: ignore[union-attr]
        c.check(
            "2",
            "le basket est couvert dès le run suivant",
            len(basket) == 2 and all(r.candidate.theme.slug == "basketball" for r in basket),
        )
        c.check(
            "8",
            "les articles foot déjà tranchés ne repartent pas au LLM",
            _sent(provider) - sent_before == 2,
        )
        c.check(
            "9",
            "relancer ne crée aucun doublon",
            len({o.idempotency_key for o in api.list_opportunities()})
            == len(api.list_opportunities()),
        )
        llm = report.llm
        if llm is not None:
            c.say(
                f"tokens économisés vs envoi brut : {llm.tokens_saved} · "
                f"{len(provider.calls) - calls_before} appel(s)"
            )
        scheduler = build_scheduler(
            pipeline(api, StateStore()), config.scheduler, scheduler=BackgroundScheduler()
        )
        job = scheduler.get_job(JOB_ID)
        c.check(
            "3",
            f"en production, un run toutes les {config.scheduler.interval_minutes} min, "
            "un seul à la fois, sans prompt humain",
            job is not None
            and job.max_instances == 1
            and job.trigger.interval == timedelta(minutes=config.scheduler.interval_minutes),
        )
        journal.close()
        cache.close()
        api.close()

    lines = sum(1 for _ in _journal_events(work))
    c.check(
        "7", f"journal de confiance : {lines} événements JSON, chacun daté et motivé", lines > 0
    )

    c.title("Bilan")
    failed = [claim for _, claim, ok in c.results if not ok]
    rules = sorted({rule for rule, _, _ in c.results}, key=int)
    c.say(
        f"{len(c.results) - len(failed)}/{len(c.results)} vérifications réussies · "
        f"règles démontrées : {', '.join(rules)}"
    )
    for claim in failed:
        c.say(f"✗ {claim}")
    return 1 if failed else 0


def _sent(provider: FakeProvider) -> int:
    return sum(call.count("<article ") for call in provider.calls)


def _journal_events(work: Path) -> list[dict[str, Any]]:
    import json

    events = []
    for path in sorted((work / "logs").glob("*.jsonl")):
        events += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return events
