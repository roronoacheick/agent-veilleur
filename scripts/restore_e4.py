"""Restauration de la base de l'équipe (e4) depuis un backup.

Réinjecte opportunités, questions et logs via l'API (clé d'écriture). Idempotent :
une opportunité/question déjà présente (même clé d'idempotence dans ``extra``) n'est pas
recréée — on peut donc relancer sans risque après un vidage de la base.

Usage : python scripts/restore_e4.py [chemin_backup.json]   (défaut : backups/latest.json)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import httpx

UA = "AgentVeilleur/restore"

# Champs autorisés à l'écriture (schémas *Creation* de l'app d'équipe).
OPP = ("thematique_id", "entite_id", "type", "titre", "resume", "date_evenement",
       "fenetre_debut", "fenetre_fin", "score", "score_justification", "sensibilite",
       "sensibilite_raison", "fiabilite", "statut", "resultat", "sources", "extra")  # fmt: skip
QUE = ("question", "contexte", "objet", "sources", "priorite", "statut", "extra")
LOG = ("horodatage", "cycle", "action", "raison", "sources", "resultat", "doutes",
       "tokens_entree", "tokens_sortie", "modele", "statut", "resume", "extra")  # fmt: skip


def load_env() -> dict[str, str]:
    env = dict(os.environ)
    p = Path(".env")
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env


def pick(row: dict, fields: tuple[str, ...]) -> dict:
    out = {k: row[k] for k in fields if row.get(k) is not None}
    # Un agent ne peut pas rendre une question « repondue » : on la rouvre.
    if out.get("statut") == "repondue":
        out["statut"] = "ouverte"
    return out


def key_of(row: dict) -> str | None:
    extra = row.get("extra")
    if isinstance(extra, dict):
        k = extra.get("cle_idempotence")
        return k if isinstance(k, str) else None
    return None


def existing_keys(client: httpx.Client, path: str) -> set[str]:
    keys: set[str] = set()
    page = 1
    while True:
        r = client.get(path, params={"page": page, "par_page": 200, "inclure_supprimes": 1})
        if r.status_code != 200:
            return keys
        body = r.json()
        data = body.get("data") or []
        for row in data:
            k = key_of(row)
            if k:
                keys.add(k)
        pages = int((body.get("meta") or {}).get("pages") or 1)
        if page >= pages or not data:
            return keys
        page += 1
        time.sleep(0.5)


def main() -> int:
    env = load_env()
    base = env.get("VEILLEUR_EQUIPE_API_URL", "https://e4.dia3.certif.academy/api/v1").rstrip("/")
    key = env.get("VEILLEUR_EQUIPE_API_KEY")
    if not key:
        print("VEILLEUR_EQUIPE_API_KEY manquante", flush=True)
        return 1
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("backups/latest.json")
    snap = json.loads(path.read_text(encoding="utf-8"))
    client = httpx.Client(
        base_url=base,
        headers={"Authorization": f"Bearer {key}", "User-Agent": UA, "Accept": "application/json"},
        timeout=30,
    )
    plan = (("opportunites", OPP, True), ("questions", QUE, True), ("logs", LOG, False))
    for res, fields, dedup in plan:
        rows = snap.get(res) or []
        known = existing_keys(client, "/" + res) if dedup else set()
        created = skipped = failed = 0
        for row in rows:
            k = key_of(row)
            if dedup and k and k in known:
                skipped += 1
                continue
            payload = pick(row, fields)
            try:
                r = client.post("/" + res, json=payload)
                if r.status_code in (200, 201):
                    created += 1
                elif r.status_code == 429:
                    time.sleep(2)
                    created += 1 if client.post("/" + res, json=payload).status_code < 300 else 0
                else:
                    failed += 1
                    if failed <= 3:
                        print(f"  {res} refusé {r.status_code}: {r.text[:120]}", flush=True)
            except httpx.HTTPError as exc:
                failed += 1
                print(f"  {res} erreur: {exc}", flush=True)
            time.sleep(0.55)  # 120 req/min
        print(f"{res}: créés={created} ignorés={skipped} échecs={failed}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
