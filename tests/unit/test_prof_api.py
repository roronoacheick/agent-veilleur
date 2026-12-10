"""Client des API du prof, testé contre une imitation en mémoire (aucun appel réseau)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from veilleur.api_client import ApiRequestError, ApiUnavailableError, ProfApiClient
from veilleur.api_client import prof_mapping as m
from veilleur.api_client.prof import _Api, load_entity_facts
from veilleur.domain.keys import idempotency_key
from veilleur.domain.models import (
    EntityUpdate,
    OpportunityCreate,
    OpportunityType,
    QuestionCreate,
    QuestionReason,
    ScoreBreakdown,
    SourceRef,
)
from veilleur.llm.schemas import LlmCall, Usage

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
REQUIRED = {
    "thematique_id",
    "type",
    "titre",
    "resume",
    "score",
    "score_justification",
    "sensibilite",
    "fiabilite",
    "sources",
}


def _name(request: httpx.Request) -> str:
    """« /api/v1/opportunites » → « opportunites » (le préfixe vient de l'URL de base)."""
    assert request.url.path.startswith("/api/v1/")
    return request.url.path.removeprefix("/api/v1/")


class FakeProf:
    """Les deux apps du prof : référentiel en lecture, base d'équipe en écriture."""

    def __init__(self) -> None:
        self.themes = [
            {"id": 1, "slug": "football", "nom": "Football", "active": True},
            {"id": 3, "slug": "rugby", "nom": "Rugby", "active": False},
        ]
        self.entities = [
            {"id": 3, "thematique_id": 1, "type": "club", "nom": "Olympique Lyonnais",
             "alias": ["OL"], "pays": "France", "ville": "Lyon", "active": True},
            {"id": 13, "thematique_id": 1, "type": "club", "nom": "Olympique de Valmont",
             "alias": ["OV"], "ville": "Valmont", "active": False},
        ]  # fmt: skip
        self.charte = [
            {"id": 1, "rubrique": "ton", "titre": "Ton", "contenu": "Complice.", "reseau": None},
            {"id": 5, "rubrique": "interdits", "titre": "Interdits",
             "contenu": "Pas de rebond sur un drame.", "reseau": None},
        ]  # fmt: skip
        self.profil = [
            {"id": 4, "rubrique": "budget", "titre": "Budget maximal par événement",
             "contenu": "Au-delà, validation des deux cofondatrices.", "valeur": 150},
        ]  # fmt: skip
        self.zones = [
            {"id": 4, "nom": "Lyon", "type": "ville", "priorite": 2, "active": True},
            {"id": 1, "nom": "Paris", "type": "ville", "priorite": 1, "active": True},
            {"id": 9, "nom": "Valmont", "type": "ville", "priorite": 1, "active": False},
        ]
        self.tables: dict[str, list[dict[str, Any]]] = {
            "opportunites": [],
            "questions": [],
            "logs": [],
        }
        self.requests: list[httpx.Request] = []
        self.throttle_next = 0
        self.post_failures: list[str] = []  # after_write, late_write, before_write ou 503
        self.pending_write: list[Any] | None = None

    def reference(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("user-agent", "").startswith("python-httpx"):
            return httpx.Response(403, text="<html>403 Forbidden</html>")
        if request.method != "GET":
            return httpx.Response(403, json={"erreur": {"code": "lecture_seule", "message": "x"}})
        rows = {
            "thematiques": self.themes,
            "entites": self.entities,
            "sources": [],
            "charte": self.charte,
            "profil": self.profil,
            "zones": self.zones,
        }
        return self._page(rows[_name(request)], request)

    def equipe(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.throttle_next:
            self.throttle_next -= 1
            return httpx.Response(429, headers={"retry-after": "1"}, json={"erreur": {}})
        name, _, entry = _name(request).partition("/")
        table = self.tables[name]
        if self.pending_write and request.method == "GET":  # écriture tardive : visible ensuite
            self.pending_write[1] -= 1
            if self.pending_write[1] < 0:
                table.append(self.pending_write[0])
                self.pending_write = None
        if entry:
            [row] = [r for r in table if r["id"] == int(entry)] or [None]
            if row is None:
                return httpx.Response(404, json={"erreur": {"code": "introuvable"}})
            if request.method == "PATCH":
                row.update(json.loads(request.content))
            return httpx.Response(200, json=row)
        if request.method == "GET":
            return self._page(table, request)
        failure = self.post_failures.pop(0) if self.post_failures else None
        if failure == "before_write":
            raise httpx.ReadTimeout("délai dépassé", request=request)
        if failure == "503":
            return httpx.Response(503, json={"erreur": {}})
        body = json.loads(request.content)
        if isinstance(body, list):  # lot (500 au plus) : tout ou rien, comme l'API du prof
            if len(body) > 500:
                return httpx.Response(422, json={"erreur": {"code": "validation"}})
            start = len(table) + 1
            table.extend({**row, "id": start + i} for i, row in enumerate(body))
            if failure == "after_write":
                raise httpx.ReadTimeout("délai dépassé après l'enregistrement", request=request)
            ids = list(range(start, start + len(body)))
            return httpx.Response(201, json={"crees": len(body), "ids": ids})
        if _name(request) == "opportunites":
            missing = REQUIRED - body.keys()
            if missing or not 0 <= body["score"] <= 10:
                details = dict.fromkeys(missing, "Requis.")
                return httpx.Response(
                    422,
                    json={"erreur": {"code": "validation", "message": "x", "details": details}},
                )
        row = {**body, "id": len(table) + 1, "created_at": "2026-12-08T15:00:00Z"}
        if failure == "late_write":  # enregistrée, mais invisible pendant 2 lectures
            self.pending_write = [row, 2]
            raise httpx.ReadTimeout("délai dépassé, écriture encore en cours", request=request)
        table.append(row)
        if failure == "after_write":
            raise httpx.ReadTimeout("délai dépassé après l'enregistrement", request=request)
        return httpx.Response(201, json=row)

    @staticmethod
    def _page(rows: list[dict[str, Any]], request: httpx.Request) -> httpx.Response:
        for field in ("action", "titre", "objet"):
            if value := request.url.params.get(field):
                rows = [r for r in rows if r.get(field) == value]
        if request.url.params.get("tri") == "-id":
            rows = sorted(rows, key=lambda r: -r["id"])
        size = int(request.url.params.get("par_page", 50))
        page = int(request.url.params.get("page", 1))
        chunk = rows[(page - 1) * size : page * size]
        pages = max(1, -(-len(rows) // size))
        return httpx.Response(
            200, json={"data": chunk, "meta": {"total": len(rows), "page": page, "pages": pages}}
        )


def _api(handler: Any, sleeps: list[float], ua: str = "AgentVeilleur/test") -> _Api:
    return _Api(
        "https://x/api/v1",
        "cle-test",
        user_agent=ua,
        timeout_s=5,
        max_retries=3,
        http_client=httpx.Client(
            transport=httpx.MockTransport(handler), base_url="https://x/api/v1"
        ),
        sleep=sleeps.append,
    )


@pytest.fixture
def prof() -> FakeProf:
    return FakeProf()


def _client(prof: FakeProf, sleeps: list[float] | None = None) -> ProfApiClient:
    sleeps = [] if sleeps is None else sleeps
    return ProfApiClient(
        _api(prof.reference, sleeps),
        _api(prof.equipe, sleeps),
        entity_facts={
            "Olympique Lyonnais": {
                "founded": "1950-08-03",
                "source_url": "https://fr.wikipedia.org/wiki/Olympique_lyonnais",
            }
        },
    )


def _opportunity(**overrides: Any) -> OpportunityCreate:
    data: dict[str, Any] = {
        "idempotency_key": idempotency_key("test", overrides.get("title", "OL")),
        "theme_id": 1,
        "type": OpportunityType.ANNIVERSARY,
        "title": "L'Olympique Lyonnais fête ses 76 ans",
        "summary": "Le 03/08/2026 : 76e anniversaire de la fondation de l'OL.",
        "entity_ids": [3],
        "event_date": date(2026, 12, 10),
        "sources": [
            SourceRef(
                url="https://fr.wikipedia.org/wiki/Olympique_lyonnais",
                title="Olympique lyonnais",
                publisher="Wikipédia",
                published_at=NOW,
                reliability=0.9,
            )
        ],
        "score": ScoreBreakdown(
            relevance=80,
            freshness=70,
            virality=50,
            reliability=90,
            total=74,
            explanation="Anniversaire d'un club suivi, date vérifiée.",
        ),
        "detected_at": NOW,
    }
    data.update(overrides)
    return OpportunityCreate(**data)


# ─── Lecture du référentiel ───────────────────────────────────────


def test_reads_reference_with_honest_identity_and_bearer_key(prof: FakeProf) -> None:
    with _client(prof) as api:
        themes = api.list_themes()
        entities = api.list_entities(1)
    assert [t.slug for t in themes] == ["football"]  # rugby inactif
    assert [e.name for e in entities] == ["Olympique Lyonnais"]  # piège inactif écarté
    ol = entities[0]
    assert ol.aliases == ["OL"]
    assert ol.zone == "Lyon"
    assert ol.metadata["founded"] == "1950-08-03"  # fait vérifié local, pour l'anniversaire
    request = prof.requests[0]
    assert request.headers["authorization"] == "Bearer cle-test"
    assert request.headers["user-agent"] == "AgentVeilleur/test"
    assert request.url.params["par_page"] == "200"


def test_web_server_refusal_is_a_clear_error(prof: FakeProf) -> None:
    api = _api(prof.reference, [], ua="python-httpx/0.28")
    with pytest.raises(ApiRequestError, match="403"):
        api.all("/thematiques")


def test_reference_is_read_only_from_the_dashboard(prof: FakeProf) -> None:
    with _client(prof) as api, pytest.raises(ApiRequestError, match="lecture seule"):
        api.update_entity(3, EntityUpdate(active=False))


def test_pagination_follows_meta_pages(prof: FakeProf) -> None:
    prof.entities = [{**prof.entities[0], "id": i, "nom": f"Club {i}"} for i in range(1, 451)]
    with _client(prof) as api:
        assert len(api.list_entities(active_only=False)) == 450
    pages = [r.url.params["page"] for r in prof.requests]
    assert pages == ["1", "2", "3"]


# ─── Écriture ─────────────────────────────────────────────────────


def test_opportunity_is_translated_to_the_prof_schema(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.set_cycle("c-001")
        result = api.create_opportunity(_opportunity())
    assert result.created
    [row] = prof.tables["opportunites"]
    assert row["type"] == "date_anniversaire"
    assert row["score"] == 7  # 74/100 → 7/10
    assert "pertinence 80/100" in row["score_justification"]
    assert row["sensibilite"] == "faible"
    assert row["fiabilite"] == "confirme"
    assert row["entite_id"] == 3
    assert row["statut"] == "a_venir"
    assert row["date_evenement"] == "2026-12-10T00:00:00+01:00"
    assert row["fenetre_fin"] == "2026-12-11T23:59:00+01:00"
    assert row["sources"] == ["https://fr.wikipedia.org/wiki/Olympique_lyonnais"]
    assert row["extra"]["cle_idempotence"] == _opportunity().idempotency_key
    # Chaque écriture est tracée dans les logs de l'équipe.
    [entry] = prof.tables["logs"]
    assert entry["action"] == "ecriture"
    assert entry["resultat"] == "opportunites/1"
    assert entry["cycle"] == "c-001"


def test_same_opportunity_is_never_written_twice_even_after_restart(prof: FakeProf) -> None:
    with _client(prof) as api:
        assert api.create_opportunity(_opportunity()).status == "created"
        assert api.create_opportunity(_opportunity()).status == "duplicate"
    with _client(prof) as fresh:  # nouvel agent : relit la base avant d'écrire
        again = fresh.create_opportunity(_opportunity())
    assert again.status == "duplicate"
    assert again.id == 1
    assert len(prof.tables["opportunites"]) == 1
    listing = [r for r in prof.requests if r.method == "GET" and _name(r) == "opportunites"]
    assert listing[-1].url.params["inclure_supprimes"] == "1"  # une suppression humaine reste


def test_timeout_after_server_write_is_not_sent_again(prof: FakeProf) -> None:
    prof.post_failures = ["after_write"]
    with _client(prof) as api:
        result = api.create_opportunity(_opportunity())
        assert api.create_opportunity(_opportunity()).status == "duplicate"
    assert result.status == "created"
    assert result.id == 1
    assert len(prof.tables["opportunites"]) == 1


@pytest.mark.parametrize("failure", ["before_write", "503"])
def test_failed_write_not_recorded_is_retried_once(prof: FakeProf, failure: str) -> None:
    prof.post_failures = [failure]
    with _client(prof) as api:
        assert api.create_opportunity(_opportunity()).created
    assert len(prof.tables["opportunites"]) == 1
    posts = [r for r in prof.requests if r.method == "POST" and _name(r) == "opportunites"]
    assert len(posts) == 2


def test_write_gives_up_after_max_retries(prof: FakeProf) -> None:
    prof.post_failures = ["503"] * 4
    with _client(prof) as api, pytest.raises(ApiUnavailableError):
        api.create_opportunity(_opportunity())
    assert prof.tables["opportunites"] == []


def test_log_is_retried_rather_than_lost(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.create_opportunity(_opportunity())
        prof.post_failures = ["503"]
        api.record_run("cycle-1", {"created": 1})
    assert [row["action"] for row in prof.tables["logs"]] == ["ecriture", "resume"]


def test_sensitive_single_source_is_flagged(prof: FakeProf) -> None:
    opp = _opportunity(
        title="Rumeur de transfert à l'OL",
        sensitive=True,
        sensitive_reason="blessure d'un joueur",
        event_date=None,
        sources=[
            SourceRef(
                url="https://blog.example.org/rumeur",
                title="Rumeur",
                publisher="Blog",
                published_at=NOW,
                reliability=0.4,
            )
        ],
    )
    with _client(prof) as api:
        api.create_opportunity(opp)
    [row] = prof.tables["opportunites"]
    assert row["sensibilite"] == "elevee"
    assert row["sensibilite_raison"] == "blessure d'un joueur"
    assert row["fiabilite"] == "rumeur"
    assert row["statut"] == "en_cours"
    assert row["date_evenement"] is None


def test_rate_limit_waits_then_succeeds(prof: FakeProf) -> None:
    sleeps: list[float] = []
    prof.throttle_next = 1
    with _client(prof, sleeps) as api:
        assert api.create_question(
            QuestionCreate(
                idempotency_key=idempotency_key("q", 1),
                theme_id=1,
                reason=QuestionReason.CONTRADICTORY,
                question="Le match OL - LOSC est-il reporté ?",
                context="Deux sources se contredisent.",
                source_urls=["https://a.example.org/1"],
                created_at=NOW,
            )
        ).created
    assert 1.0 in sleeps  # Retry-After respecté
    [row] = prof.tables["questions"]
    assert row["priorite"] == "haute"
    assert row["extra"]["raison"] == "contradictory"


def test_validation_error_details_are_reported(prof: FakeProf) -> None:
    api = _api(prof.equipe, [])
    with pytest.raises(ApiRequestError, match="validation") as err:
        api.post("/opportunites", {"titre": "x"})
    assert err.value.status_code == 422
    assert "Requis" in err.value.detail


def test_run_summary_goes_to_team_logs(prof: FakeProf) -> None:
    summary = {
        "funnel": {"collected": 40, "candidates": 12},
        "created": 3,
        "duplicates": 2,
        "questions": 1,
        "security_events": 1,
        "errors": 0,
        "llm": {"model": "openai/gpt-oss-20b", "deferred": 4, "tokens": {"input": 900,
                "cache_read": 100, "output": 300}},
    }  # fmt: skip
    with _client(prof) as api:
        api.record_run("c-002", summary)
    [entry] = prof.tables["logs"]
    assert entry["action"] == "resume"
    assert entry["statut"] == "succes"
    assert entry["resume"].startswith("Cycle c-002 : 40 articles lus")
    # Tokens déclarés par les lignes appel_llm, pas par le résumé (sinon comptés deux fois).
    assert (entry["tokens_entree"], entry["tokens_sortie"]) == (None, None)
    assert entry["extra"]["bilan"]["llm"]["tokens"]["output"] == 300
    assert "quarantaine" in entry["doutes"]
    assert "reportés" in entry["doutes"]


def _call(status: str = "succes", **overrides: Any) -> LlmCall:
    data: dict[str, Any] = {
        "at": NOW,
        "action": "appel_llm",
        "model": "openai/gpt-oss-20b",
        "usage": Usage(input_tokens=400, cache_read_tokens=1100, output_tokens=300),
        "status": status,
        "items": 8,
    }
    data.update(overrides)
    return LlmCall(**data)


def test_each_llm_call_is_declared_in_one_batch_at_end_of_cycle(prof: FakeProf) -> None:
    calls = [_call(), _call("echec", attempt=2, error="JSON non conforme")]
    with _client(prof) as api:
        api.record_run("c-003", {"created": 1}, llm_calls=calls)
    posts = [r for r in prof.requests if r.method == "POST" and _name(r) == "logs"]
    assert len(posts) == 1  # un seul envoi pour tout le cycle
    first, failed, summary = prof.tables["logs"]
    assert first["action"] == "appel_llm"
    assert first["cycle"] == "c-003"
    assert first["modele"] == "openai/gpt-oss-20b"
    assert first["tokens_entree"] == 1500  # 400 + 1100 lus en cache, comme déclaré par Groq
    assert first["tokens_sortie"] == 300
    assert first["extra"]["tokens"]["cache_read"] == 1100
    assert failed["statut"] == "echec"
    assert failed["doutes"] == "JSON non conforme"
    assert "tentative 2" in failed["raison"]
    assert summary["action"] == "resume"


def test_tokens_of_a_cycle_are_declared_once_in_the_logs_table(prof: FakeProf) -> None:
    # Le résumé ne redéclare pas les tokens des lignes appel_llm : la somme reste juste.
    summary = {"llm": {"model": "openai/gpt-oss-20b", "tokens": {"input": 800, "output": 600}}}
    with _client(prof) as api:
        api.record_run("c-004", summary, llm_calls=[_call(), _call()])
    logs = prof.tables["logs"]
    declared = sum((r.get("tokens_entree") or 0) + (r.get("tokens_sortie") or 0) for r in logs)
    assert declared == 2 * (1500 + 300)
    assert logs[-1]["tokens_entree"] is None
    assert logs[-1]["extra"]["tokens_declares"] == "lignes appel_llm"


def test_cycle_summary_never_declares_tokens(prof: FakeProf) -> None:
    # Les appels LLM sont journalisés dès l'étape LLM : le résumé ne les recompte jamais.
    summary = {"llm": {"model": "openai/gpt-oss-20b", "tokens": {"input": 800, "output": 600}}}
    with _client(prof) as api:
        api.record_llm_calls("c-005", [_call()])
        api.record_run("c-005", summary)
    calls, resume = prof.tables["logs"]
    assert (calls["tokens_entree"], calls["tokens_sortie"]) == (1500, 300)
    assert (resume["tokens_entree"], resume["tokens_sortie"]) == (None, None)
    assert resume["extra"]["bilan"]["llm"]["tokens"]["input"] == 800


def test_slow_server_never_doubles_a_batch_of_logs(prof: FakeProf) -> None:
    # Bug du 09/12 : lot enregistré, réponse perdue, lot renvoyé → tokens comptés deux fois.
    prof.post_failures = ["after_write"]
    with _client(prof) as api:
        api.record_run("c-005", {"created": 1}, llm_calls=[_call(), _call()])
    assert [e["action"] for e in prof.tables["logs"]] == ["appel_llm", "appel_llm", "resume"]


def test_slow_server_never_doubles_a_single_log(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.set_cycle("c-006")
        prof.post_failures = ["", "after_write"]  # l'opportunité passe, son log traîne
        api.create_opportunity(_opportunity())
    assert [e["action"] for e in prof.tables["logs"]] == ["ecriture"]


def test_batch_not_recorded_is_sent_again(prof: FakeProf) -> None:
    prof.post_failures = ["before_write"]
    with _client(prof) as api:
        api.record_run("c-007", {"created": 1}, llm_calls=[_call()])
    assert len(prof.tables["logs"]) == 2  # renvoyé une fois, enregistré une fois


def test_more_than_500_logs_are_split_into_batches(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.record_run("c-004", {}, llm_calls=[_call() for _ in range(600)])
    posts = [r for r in prof.requests if r.method == "POST" and _name(r) == "logs"]
    assert [len(json.loads(p.content)) for p in posts] == [500, 101]
    assert len(prof.tables["logs"]) == 601


# ─── Relecture (dashboard) ────────────────────────────────────────


def test_written_opportunity_reads_back_identically(prof: FakeProf) -> None:
    original = _opportunity()
    with _client(prof) as api:
        api.create_opportunity(original)
        [back] = api.list_opportunities()
    assert back.idempotency_key == original.idempotency_key
    assert back.score == original.score
    assert back.entity_ids == [3]
    assert back.event_date == date(2026, 12, 10)
    assert back.type == OpportunityType.ANNIVERSARY


def test_human_entry_without_extra_is_still_readable() -> None:
    row = {
        "id": 9,
        "thematique_id": 1,
        "type": "autre",
        "titre": "Saisie à la main",
        "resume": "Une opportunité ajoutée dans le dashboard du prof.",
        "score": 6,
        "score_justification": "Intuition humaine.",
        "sensibilite": "ne_pas_traiter",
        "fiabilite": "rumeur",
        "sources": ["https://example.org/a"],
        "created_at": "2026-12-08T10:00:00Z",
    }
    opp = m.opportunity_from_prof(row)
    assert opp is not None
    assert opp.score.total == 60
    assert opp.sensitive
    assert m.question_from_prof({"id": 2, "question": "Qui ?", "statut": "repondue",
                                 "reponse": "Le club."}).answer == "Le club."  # type: ignore[union-attr]  # fmt: skip


def test_entity_facts_file_is_valid() -> None:
    from pathlib import Path

    facts = load_entity_facts(Path(__file__).resolve().parents[2] / "config/entity_facts.yaml")
    assert facts, "au moins un fait vérifié"
    for values in facts.values():
        assert date.fromisoformat(values["founded"])
        assert values["source_url"].startswith("https://")


# ─── Bout en bout : l'agent complet contre les API du prof ────────


def test_full_run_writes_to_team_base_and_logs_the_cycle(prof: FakeProf) -> None:
    from tests.helpers import pipeline_config
    from veilleur.collectors import CollectorRegistry, EntityAnniversaryCollector
    from veilleur.config import SourcesFile
    from veilleur.pipeline import Pipeline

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
    two_days_before = datetime(2027, 8, 1, 9, 0, tzinfo=UTC)
    registry = CollectorRegistry([EntityAnniversaryCollector()])
    with _client(prof) as api:
        pipeline = Pipeline(
            api, sources, pipeline_config(), registry, clock=lambda: two_days_before
        )
        first = pipeline.run_once()
        second = pipeline.run_once()  # même jour, même anniversaire : aucun doublon
    assert first.errors == []
    assert first.created == 1
    assert second.created == 0
    [row] = prof.tables["opportunites"]
    assert row["titre"] == "Olympique Lyonnais fête ses 77 ans d'existence"
    assert row["type"] == "date_anniversaire"
    assert row["entite_id"] == 3
    assert row["thematique_id"] == 1
    actions = [e["action"] for e in prof.tables["logs"]]
    assert actions == ["ecriture", "resume", "resume"]
    assert prof.tables["logs"][0]["cycle"] == first.run_id


def test_changes_are_read_with_since_on_the_whole_referential(prof: FakeProf) -> None:
    since = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
    rows = _client(prof).changes_since(since)

    reads = prof.requests
    assert sorted(_name(r) for r in reads) == ["entites", "sources", "thematiques"]
    assert {r.url.params["since"] for r in reads} == {"2026-12-09T22:00:00+00:00"}
    assert {r.url.params["inclure_supprimes"] for r in reads} == {"1"}
    assert {row["_table"] for row in rows} == {"thematiques", "entites"}


def test_cursor_is_kept_in_the_team_app(prof: FakeProf) -> None:
    client = _client(prof)
    assert client.load_cursor() is None

    client.save_cursor({"depuis": "2026-12-09T22:00:00+00:00", "vus": []}, "premier passage")
    client.save_cursor({"depuis": "2026-12-09T22:02:00+00:00", "vus": ["entites:3:x"]}, "Lens")

    assert _client(prof).load_cursor() == {
        "depuis": "2026-12-09T22:02:00+00:00",
        "vus": ["entites:3:x"],
    }
    assert {r["action"] for r in prof.tables["logs"]} == {"curseur"}


def _founding_question(n: int) -> QuestionCreate:
    return QuestionCreate(
        idempotency_key=idempotency_key("missing-founding-date", 1, n),
        theme_id=1,
        reason=QuestionReason.MISSING_INFO,
        question="Quelle est la date exacte de fondation du Paris Saint-Germain ?",
        context="Aucune date vérifiée : mis de côté en attendant la réponse.",
        subject="entites/1",
        created_at=NOW,
    )


def test_question_says_what_it_is_about_and_what_is_set_aside(prof: FakeProf) -> None:
    with _client(prof) as api:
        assert api.create_question(_founding_question(1)).created

    [row] = prof.tables["questions"]
    assert row["objet"] == "entites/1"
    [log] = [entry for entry in prof.tables["logs"] if entry["action"] == "question"]
    assert "mis de côté" in log["raison"]
    assert "le reste du cycle continue" in log["raison"]


def test_no_second_question_while_one_is_open_on_the_same_object(prof: FakeProf) -> None:
    with _client(prof) as api:
        first = api.create_question(_founding_question(1))
        again = api.create_question(_founding_question(2))

    assert (again.status, again.id) == ("duplicate", first.id)
    assert len(prof.tables["questions"]) == 1


def test_a_closed_question_does_not_block_a_new_one(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.create_question(_founding_question(1))
        prof.tables["questions"][0]["statut"] = "close"
        assert api.create_question(_founding_question(2)).created


def test_late_server_write_is_found_before_writing_again(prof: FakeProf) -> None:
    """Cette nuit : écriture enregistrée sans réponse, relue trop tôt, puis doublée."""
    prof.post_failures = ["late_write"]
    sleeps: list[float] = []
    with _client(prof, sleeps) as api:
        result = api.create_opportunity(_opportunity())

    assert (result.status, result.id) == ("created", 1)
    assert len(prof.tables["opportunites"]) == 1
    posts = [r for r in prof.requests if r.method == "POST" and _name(r) == "opportunites"]
    assert len(posts) == 1
    assert sum(sleeps) >= 2.0  # on a laissé le temps au serveur


def test_entry_written_elsewhere_since_the_cycle_started_is_not_doubled(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.set_cycle("c1")
        api.create_opportunity(_opportunity(title="Autre"))  # lecture de l'app en début de cycle
        with _client(prof) as other_agent:
            other_agent.create_opportunity(_opportunity())
        again = api.create_opportunity(_opportunity())

    assert again.status == "duplicate"
    assert len(prof.tables["opportunites"]) == 2


def test_each_cycle_rereads_the_app(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.set_cycle("c1")
        api.create_opportunity(_opportunity(title="Autre"))
        prof.tables["opportunites"].clear()  # la base a changé entre deux cycles
        api.set_cycle("c2")
        assert api.create_opportunity(_opportunity(title="Autre")).status == "created"


def test_existing_entry_is_updated_not_duplicated(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.create_opportunity(_opportunity())
        prof.tables["opportunites"][0].update(statut="en_cours", score=1)  # humain + ancien score
        result = api.create_opportunity(_opportunity())

    assert result.status == "updated"
    [row] = prof.tables["opportunites"]
    assert row["score"] != 1
    assert row["statut"] == "en_cours"  # le choix de l'équipe n'est pas touché
    [update] = [e for e in prof.tables["logs"] if e["action"] == "mise_a_jour"]
    assert "score" in update["raison"]


def test_unchanged_or_deleted_entry_is_left_alone(prof: FakeProf) -> None:
    with _client(prof) as api:
        api.create_opportunity(_opportunity())
        assert api.create_opportunity(_opportunity()).status == "duplicate"
        prof.tables["opportunites"][0].update(deleted_at="2026-12-10T09:00:00Z", score=1)
        assert api.create_opportunity(_opportunity()).status == "duplicate"

    assert prof.tables["opportunites"][0]["score"] == 1
    assert not [r for r in prof.requests if r.method == "PATCH"]
