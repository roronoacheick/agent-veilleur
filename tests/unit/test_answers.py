from __future__ import annotations

from datetime import date

import pytest

from tests.unit.test_prof_api import FakeProf, _client
from veilleur.domain.answers import answer_date, answer_url, answer_verdict


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1950-08-03 https://fr.wikipedia.org/wiki/OL", date(1950, 8, 3)),
        ("Fondé le 3 août 1950, voir le site", date(1950, 8, 3)),
        ("le 1er janvier 1900", date(1900, 1, 1)),
        ("03/08/1950", date(1950, 8, 3)),
        ("aucune idée", None),
        ("31/02/1950", None),
    ],
)
def test_dates_are_read_from_human_answers(text: str, expected: date | None) -> None:
    assert answer_date(text) == expected


def test_url_and_verdict() -> None:
    assert (
        answer_url("voir https://fr.wikipedia.org/wiki/OL.") == "https://fr.wikipedia.org/wiki/OL"
    )
    assert answer_url("pas de lien") is None
    assert answer_verdict("Oui, on le garde") is True
    assert answer_verdict("non.") is False
    assert answer_verdict("je ne sais pas") is None


def _question(prof: FakeProf, reponse: str, objet: str = "entites/3") -> dict:
    row = {
        "id": len(prof.tables["questions"]) + 1,
        "question": "Quelle est la date exacte de fondation de « Olympique Lyonnais » ?",
        "contexte": "Aucune date vérifiée.",
        "objet": objet,
        "statut": "repondue",
        "reponse": reponse,
    }
    prof.tables["questions"].append(row)
    return row


def test_founding_date_answer_is_applied_next_cycle_then_closed() -> None:
    prof = FakeProf()
    row = _question(prof, "3 août 1950 — https://fr.wikipedia.org/wiki/Olympique_lyonnais")
    with _client(prof) as api:
        api.set_cycle("matin")
        answers = api.read_answers()
        api.use_answers(answers)
        [ol] = [e for e in api.list_entities() if e.id == 3]
        again = api.read_answers()  # cycle suivant : relue, pas réappliquée

    assert answers.applied == 1
    assert again.applied == 0
    assert again.facts[3]["founded"] == "1950-08-03"  # toujours relue depuis l'app
    assert ol.metadata["founded"] == "1950-08-03"
    assert ol.metadata["source_url"] == "https://fr.wikipedia.org/wiki/Olympique_lyonnais"
    assert row["statut"] == "close"
    [log] = [e for e in prof.tables["logs"] if e["action"] == "reponse_appliquee"]
    assert "1950-08-03" in log["raison"]
    assert log["cycle"] == "matin"


def test_answer_without_source_reopens_the_question() -> None:
    prof = FakeProf()
    row = _question(prof, "1950")
    with _client(prof) as api:
        answers = api.read_answers()

    assert answers.facts == {}
    assert answers.applied == 0
    assert row["statut"] == "ouverte"
    assert "inutilisable" in row["contexte"]


def test_yes_or_no_on_a_set_aside_article() -> None:
    prof = FakeProf()
    url = "https://foot.example.org/seminaire"
    _question(prof, "Non, trop cher", objet=url)
    with _client(prof) as api:
        answers = api.read_answers()
    assert answers.refused == {url}
    assert answers.approved == set()
