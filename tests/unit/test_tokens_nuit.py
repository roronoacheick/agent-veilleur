"""Recalcul de la consommation de la nuit depuis l'export JSONL des logs (tâche 6)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

from tests.helpers import ROOT

_spec = importlib.util.spec_from_file_location("tokens_nuit", ROOT / "scripts" / "tokens_nuit.py")
assert _spec is not None
assert _spec.loader is not None
tokens_nuit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tokens_nuit)

START = tokens_nuit.parse_time("2026-12-09T19:00")
END = tokens_nuit.parse_time("2026-12-10T09:00")


def log(id_: int, action: str, cycle: str, at: str = "2026-12-09T23:00:00+00:00", **kw: Any):
    return {"id": id_, "horodatage": at, "cycle": cycle, "action": action, **kw}


def call(id_: int, cycle: str, t_in: int, t_out: int, **kw: Any) -> dict[str, Any]:
    return log(
        id_,
        "appel_llm",
        cycle,
        tokens_entree=t_in,
        tokens_sortie=t_out,
        modele="openai/gpt-oss-20b",
        statut="succes",
        **kw,
    )


def test_cycle_tokens_are_counted_once_per_call() -> None:
    rows = [
        call(1, "c1", 1000, 200),
        call(2, "c1", 900, 100, extra={"cle_envoi": "a"}),
        call(3, "c1", 900, 100, extra={"cle_envoi": "b"}),  # même appel renvoyé (bug du 09/12)
        log(4, "resume", "c1", tokens_entree=1900, tokens_sortie=300, modele="openai/gpt-oss-20b"),
        log(5, "ecriture", "c1", resultat="opportunites/7"),
        log(6, "ecriture", "c1", resultat="opportunites/7"),  # même écriture journalisée 2 fois
        log(7, "ecriture", "c1", resultat="opportunites/8"),
    ]
    result = tokens_nuit.compute(rows, START, END)
    assert result["tokens_bruts_declares"] == 1200 + 1000 + 1000 + 2200
    assert result["lignes_en_double"] == 2
    assert result["resumes_non_recomptes"] == 1
    assert result["tokens_total"] == 2200
    assert result["entrees_utiles"] == 2
    assert result["indicateur"] == 1100


def test_old_cycle_without_call_lines_is_counted_on_its_summary() -> None:
    rows = [log(1, "resume", "c0", tokens_entree=500, tokens_sortie=100, modele="m")]
    assert tokens_nuit.compute(rows, START, END)["tokens_total"] == 600


def test_only_the_night_window_is_counted(tmp_path: Path) -> None:
    rows = [
        call(1, "c1", 100, 10, at="2026-12-09T17:59:00+00:00"),  # 18 h 59 à Paris : avant
        call(2, "c2", 100, 10, at="2026-12-09T18:00:00+00:00"),  # 19 h à Paris : dedans
        call(3, "c3", 100, 10, at="2026-12-10T08:00:00+00:00"),  # 9 h à Paris : après
    ]
    path = tmp_path / "logs.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    result = tokens_nuit.compute(tokens_nuit.load(path), START, END)
    assert result["tokens_total"] == 110
    out = tmp_path / "nuit.csv"
    tokens_nuit.write_csv(result, out)
    assert "openai/gpt-oss-20b,1,1,0,100,10,110" in out.read_text(encoding="utf-8")
