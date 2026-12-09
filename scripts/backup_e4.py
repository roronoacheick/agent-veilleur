"""Sauvegarde de la base de l'équipe (e4) : opportunités, questions, logs.

Lecture seule. Lit la clé dans l'environnement (VEILLEUR_EQUIPE_API_KEY) ou dans .env.
Écrit un instantané horodaté et `backups/latest.json`. Conçu pour tourner à intervalle
régulier (planificateur de l'agent ou GitHub Actions) afin d'avoir toujours la dernière
version, même si la base est coupée ou vidée.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

UA = "AgentVeilleur/backup"


def load_env() -> dict[str, str]:
    env = dict(os.environ)
    p = Path(".env")
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env


def all_rows(client: httpx.Client, path: str) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        r = client.get(path, params={"page": page, "par_page": 200, "inclure_supprimes": 1})
        r.raise_for_status()
        body = r.json()
        data = body.get("data") if isinstance(body, dict) else body
        rows.extend(data or [])
        pages = int((body.get("meta") or {}).get("pages") or 1) if isinstance(body, dict) else 1
        if page >= pages or not data:
            return rows
        page += 1
        time.sleep(0.6)  # respect des 120 req/min


def main() -> int:
    env = load_env()
    base = env.get("VEILLEUR_EQUIPE_API_URL", "https://e4.dia3.certif.academy/api/v1").rstrip("/")
    key = env.get("VEILLEUR_EQUIPE_API_KEY")
    if not key:
        print("VEILLEUR_EQUIPE_API_KEY manquante", flush=True)
        return 1
    client = httpx.Client(
        base_url=base,
        headers={"Authorization": f"Bearer {key}", "User-Agent": UA, "Accept": "application/json"},
        timeout=30,
    )
    snapshot: dict[str, object] = {
        "pris_le": datetime.now(UTC).isoformat(),
        "base": base,
    }
    for res in ("opportunites", "questions", "logs"):
        snapshot[res] = all_rows(client, "/" + res)
        time.sleep(0.6)
    out = Path(os.environ.get("BACKUP_DIR", "backups"))
    out.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    payload = json.dumps(snapshot, ensure_ascii=False, indent=1)
    (out / f"e4-{ts}.json").write_text(payload, encoding="utf-8")
    (out / "latest.json").write_text(payload, encoding="utf-8")
    print(
        f"backup OK : opportunites={len(snapshot['opportunites'])} "  # type: ignore[arg-type]
        f"questions={len(snapshot['questions'])} logs={len(snapshot['logs'])} "  # type: ignore[arg-type]
        f"-> {out}/e4-{ts}.json",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
