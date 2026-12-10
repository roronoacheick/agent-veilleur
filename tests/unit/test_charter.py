from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.helpers import FakeWeb, make_fetcher, make_registry, pipeline_config
from tests.unit.test_prof_api import FakeProf, _client
from veilleur.api_client import prof_mapping as m
from veilleur.config import SourcesFile
from veilleur.domain.charter import Charter, CharterGuard, CharterRule, amounts
from veilleur.llm import LlmScorer
from veilleur.llm.cache import AssessmentCache
from veilleur.llm.providers import FakeProvider
from veilleur.pipeline import Pipeline

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
FEED = "https://foot.example.org/rss/charte.xml"
CHARTER = Charter(
    rules=(CharterRule("interdits", "Interdits", "Pas de rebond sur un drame."),),
    profile=(CharterRule("budget", "Budget maximal", "Au-delà, validation.", value=150),),
    zones=(("Paris", 1), ("Lyon", 2)),
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Billets à 180 € pour le derby", [180.0]),
        ("Inscription : 1 200 euros, ou 45,50 € en tribune", [1200.0, 45.0]),
        ("Le club fête ses 75 ans", []),
        ("Un budget de 3 millions", []),
    ],
)
def test_amounts_in_euros_are_read(text: str, expected: list[float]) -> None:
    assert amounts(text) == expected


def test_charter_is_read_from_the_reference_app() -> None:
    charter = _client(FakeProf()).load_charter()

    assert charter.budget_max == 150
    assert [r.rubric for r in charter.rules] == ["ton", "interdits"]
    assert charter.zones == (("Paris", 1), ("Lyon", 2))  # zone inactive ignorée
    assert "Pas de rebond sur un drame." in charter.prompt_section()


def test_over_budget_or_too_good_is_not_decided_alone() -> None:
    guard = CharterGuard(CHARTER, ["places offertes"])

    assert guard.check("Séminaire OL : 220 € l'inscription").kind == "budget"
    assert guard.check("Places offertes pour le derby").kind == "trop_belle"
    assert guard.check("Tournoi amateur, inscription 20 €") is None


def test_the_llm_receives_the_charter_and_its_version_changes_the_cache() -> None:
    scorer = LlmScorer(FakeProvider(), pipeline_config().llm, AssessmentCache())
    base = scorer.system.version

    scorer.use_charter(CHARTER)
    assert scorer.system.version == f"{base}+charte-{CHARTER.fingerprint}"
    assert "Budget maximal" in scorer.system.text
    scorer.use_charter(None)
    assert scorer.system.version == base


def test_quiet_cycle_says_nothing_was_called() -> None:
    log = m.run_log("abc", {"funnel": {"collected": 40, "candidates": 0}, "llm": {"calls": 0}})
    assert "aucun appel au LLM" in log["resume"]


def _rss(*items: tuple[str, str]) -> bytes:
    pub = (NOW - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    body = "".join(
        f"<item><title>{t}</title><link>https://foot.example.org/{i}</link>"
        f"<description>{d}</description><pubDate>{pub}</pubDate></item>"
        for i, (t, d) in enumerate(items)
    )
    channel = f"<channel><title>x</title>{body}</channel>"
    return f'<?xml version="1.0"?><rss version="2.0">{channel}</rss>'.encode()


def test_a_cycle_sets_aside_what_breaks_the_budget_and_asks() -> None:
    prof = FakeProf()
    web = FakeWeb()
    web.routes[FEED] = httpx.Response(
        200,
        content=_rss(
            ("L'OL organise un séminaire VIP", "Inscription à 300 € par personne au Groupama."),
            ("L'OL gagne le derby", "Victoire 2-0 de l'Olympique Lyonnais."),
        ),
    )
    sources = SourcesFile.model_validate(
        {"version": 1, "sources": [{"id": "foot", "name": "Foot", "kind": "rss", "url": FEED,
                                    "themes": ["football"], "reliability": 0.9}]}
    )  # fmt: skip
    with _client(prof) as api:
        report = Pipeline(
            api, sources, pipeline_config(), make_registry(make_fetcher(web)), clock=lambda: NOW
        ).run_once()

    assert report.charter["budget_max"] == 150
    [question] = [q for q in report.questions if "budget" in q.question]
    assert "300 €" in question.question
    assert report.rejections["charte: hors budget ou trop belle, mise de côté (question)"] == 1
    assert all("séminaire" not in row["titre"] for row in prof.tables["opportunites"])
    [summary] = [e for e in prof.tables["logs"] if e["action"] == "resume"]
    assert "Charte v" in summary["resume"]


def test_llm_calls_are_logged_before_any_write() -> None:
    """Un arrêt brutal pendant l'écriture ne doit pas effacer la trace des tokens consommés."""
    prof = FakeProf()
    web = FakeWeb()
    web.routes[FEED] = httpx.Response(
        200, content=_rss(("L'OL gagne le derby", "Victoire 2-0 de l'Olympique Lyonnais."))
    )
    sources = SourcesFile.model_validate(
        {"version": 1, "sources": [{"id": "foot", "name": "Foot", "kind": "rss", "url": FEED,
                                    "themes": ["football"], "reliability": 0.9}]}
    )  # fmt: skip
    scorer = LlmScorer(FakeProvider(), pipeline_config().llm, AssessmentCache())
    with _client(prof) as api:
        Pipeline(
            api,
            sources,
            pipeline_config(),
            make_registry(make_fetcher(web)),
            llm=scorer,
            clock=lambda: NOW,
        ).run_once()

    actions = [e["action"] for e in prof.tables["logs"]]
    assert actions.count("appel_llm") == 1  # envoyé une seule fois
    assert actions.index("appel_llm") < actions.index("resume")
    if "ecriture" in actions:
        assert actions.index("appel_llm") < actions.index("ecriture")


def test_a_resumed_cycle_ends_with_its_own_resume() -> None:
    summary = {"resumed": True, "interrupted_at": "write", "replayed": 23, "created": 0,
               "updated": 17, "duplicates": 6, "errors": 0}  # fmt: skip
    log = m.run_log("a74877bcfea5", summary)
    assert log["action"] == "resume"
    assert "repris après un redémarrage" in log["resume"]
    assert "23 écriture(s) rejouée(s)" in log["resume"]


def test_night_token_cap_read_from_the_app_stops_llm_calls() -> None:
    prof = FakeProf()
    prof.tables["logs"].append(
        {"id": 1, "action": "appel_llm", "tokens_entree": 290000, "tokens_sortie": 20000}
    )
    web = FakeWeb()
    web.routes[FEED] = httpx.Response(
        200, content=_rss(("L'OL gagne le derby", "Victoire 2-0 de l'Olympique Lyonnais."))
    )
    sources = SourcesFile.model_validate(
        {"version": 1, "sources": [{"id": "foot", "name": "Foot", "kind": "rss", "url": FEED,
                                    "themes": ["football"], "reliability": 0.9}]}
    )  # fmt: skip
    scorer = LlmScorer(FakeProvider(), pipeline_config().llm, AssessmentCache())
    with _client(prof) as api:
        report = Pipeline(
            api,
            sources,
            pipeline_config(),
            make_registry(make_fetcher(web)),
            llm=scorer,
            clock=lambda: NOW,
        ).run_once()

    assert report.llm.calls == 0
    assert report.token_window["restant"] == 0
    [summary] = [e for e in prof.tables["logs"] if e["action"] == "resume"]
    assert "plafond de 300000 tokens sur 12 h atteint" in summary["doutes"]
