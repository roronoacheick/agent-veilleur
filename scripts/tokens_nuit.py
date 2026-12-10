"""Recalcule la consommation d'une nuit à partir de l'export JSONL de la table ``logs``.

Mission Effective Finance, tâche 6 : un chiffre vérifiable par n'importe qui.

Entrée : un fichier JSONL, une ligne de la table ``logs`` par ligne (export du site, ou
``--depuis-api`` pour le télécharger avec la clé de .env). Sortie : un CSV par modèle et le
calcul de l'indicateur, affichés et écrits dans ``--csv``.

Règles de comptage, toutes visibles dans le CSV :
- tokens = ``tokens_entree`` + ``tokens_sortie`` déclarés par les lignes de la fenêtre ;
- un cycle qui a des lignes ``appel_llm`` est compté sur ces lignes seulement : son
  ``resume`` répétait le total du cycle avant la correction du 10/12, il serait compté
  deux fois ;
- une ligne en double (même contenu envoyé deux fois, bug corrigé le 09/12) n'est
  comptée qu'une fois ; le total brut est donné aussi ;
- entrées utiles = opportunités distinctes écrites ou mises à jour (``ecriture`` ou
  ``mise_a_jour`` → ``opportunites/<id>``).

Usage :
    python scripts/tokens_nuit.py logs.jsonl --debut 2026-12-09T19:00 --fin 2026-12-10T09:00
    python scripts/tokens_nuit.py --depuis-api logs.jsonl   # télécharge puis calcule
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
USEFUL_ACTIONS = {"ecriture", "mise_a_jour"}  # opportunité créée ou mise à jour


def parse_time(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=PARIS)


def load(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            sys.exit(f"{path}:{number} : ligne JSON illisible ({exc})")
    return rows


def download(path: Path) -> None:
    """Télécharge toute la table logs de l'équipe (lecture seule, clé lue dans .env)."""
    from veilleur.api_client.errors import ApiError
    from veilleur.api_client.prof import _Api
    from veilleur.config.settings import Settings

    settings = Settings()
    if settings.equipe_api_key is None:
        sys.exit("VEILLEUR_EQUIPE_API_KEY absente de .env")
    api = _Api(
        settings.equipe_api_url,
        settings.equipe_api_key.get_secret_value(),
        user_agent=settings.user_agent,
        timeout_s=30,
        max_retries=3,
    )
    try:
        rows = api.all("/logs", tri="id")
    except ApiError as exc:
        sys.exit(f"logs non téléchargés : {exc}")
    with path.open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(rows)} lignes téléchargées dans {path}")


def fingerprint(row: dict[str, Any]) -> tuple[Any, ...]:
    """Contenu d'une ligne, sans son id ni sa date d'enregistrement : repère les doublons."""
    extra = dict(row.get("extra") or {})
    extra.pop("cle_envoi", None)
    return (
        row.get("horodatage"),
        row.get("cycle"),
        row.get("action"),
        row.get("raison"),
        row.get("resultat"),
        json.dumps(row.get("sources"), ensure_ascii=False),
        row.get("tokens_entree"),
        row.get("tokens_sortie"),
        row.get("modele"),
        row.get("statut"),
        json.dumps(extra, sort_keys=True, ensure_ascii=False),
    )


def tokens(row: dict[str, Any]) -> tuple[int, int]:
    return int(row.get("tokens_entree") or 0), int(row.get("tokens_sortie") or 0)


def compute(rows: list[dict[str, Any]], start: datetime, end: datetime) -> dict[str, Any]:
    window = [r for r in rows if start <= parse_time(r["horodatage"]) < end]
    raw_in = sum(tokens(r)[0] for r in window)
    raw_out = sum(tokens(r)[1] for r in window)

    seen: set[tuple[Any, ...]] = set()
    unique = []
    for row in sorted(window, key=lambda r: r.get("id") or 0):
        key = fingerprint(row)
        if key not in seen:
            seen.add(key)
            unique.append(row)

    cycles_with_calls = {r.get("cycle") for r in unique if r.get("action") == "appel_llm"}
    per_model: dict[str, dict[str, int]] = defaultdict(
        lambda: {"lignes": 0, "appels_llm": 0, "echecs": 0, "tokens_entree": 0, "tokens_sortie": 0}
    )
    skipped_summaries = 0
    for row in unique:
        t_in, t_out = tokens(row)
        if not (t_in or t_out):
            continue
        if row.get("action") == "resume" and row.get("cycle") in cycles_with_calls:
            skipped_summaries += 1  # total du cycle déjà compté appel par appel
            continue
        model = per_model[row.get("modele") or "inconnu"]
        model["lignes"] += 1
        model["appels_llm"] += row.get("action") == "appel_llm"
        model["echecs"] += row.get("statut") == "echec"
        model["tokens_entree"] += t_in
        model["tokens_sortie"] += t_out

    useful = {
        r.get("resultat")
        for r in unique
        if r.get("action") in USEFUL_ACTIONS and str(r.get("resultat", "")).startswith("opport")
    }
    total = sum(m["tokens_entree"] + m["tokens_sortie"] for m in per_model.values())
    return {
        "debut": start.isoformat(),
        "fin": end.isoformat(),
        "lignes": len(window),
        "lignes_en_double": len(window) - len(unique),
        "resumes_non_recomptes": skipped_summaries,
        "cycles": len({r.get("cycle") for r in unique if r.get("action") == "resume"}),
        "tokens_bruts_declares": raw_in + raw_out,
        "par_modele": dict(per_model),
        "tokens_total": total,
        "entrees_utiles": len(useful),
        "indicateur": round(total / len(useful), 1) if useful else None,
    }


def write_csv(result: dict[str, Any], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(
            ["modele", "lignes", "appels_llm", "echecs", "tokens_entree", "tokens_sortie", "total"]
        )
        for model, m in sorted(result["par_modele"].items()):
            writer.writerow(
                [
                    model,
                    m["lignes"],
                    m["appels_llm"],
                    m["echecs"],
                    m["tokens_entree"],
                    m["tokens_sortie"],
                    m["tokens_entree"] + m["tokens_sortie"],
                ]
            )
        writer.writerow([])
        for key in (
            "debut",
            "fin",
            "cycles",
            "lignes",
            "lignes_en_double",
            "resumes_non_recomptes",
            "tokens_bruts_declares",
            "tokens_total",
            "entrees_utiles",
            "indicateur",
        ):
            writer.writerow([key, result[key]])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("jsonl", type=Path, help="export JSONL de la table logs")
    parser.add_argument("--debut", default="2026-12-09T19:00", help="heure de Paris par défaut")
    parser.add_argument("--fin", default="2026-12-10T09:00")
    parser.add_argument("--csv", type=Path, default=Path("tokens_nuit.csv"))
    parser.add_argument("--depuis-api", action="store_true", help="télécharge d'abord le JSONL")
    args = parser.parse_args()

    if args.depuis_api:
        download(args.jsonl)
    result = compute(load(args.jsonl), parse_time(args.debut), parse_time(args.fin))
    write_csv(result, args.csv)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\nCSV écrit : {args.csv}")


if __name__ == "__main__":
    main()
