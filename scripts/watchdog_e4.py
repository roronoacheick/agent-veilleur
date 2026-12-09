"""Watchdog d'auto-défense pour la base de l'équipe (e4).

À intervalle régulier, surveille sans rien casser :
- la **clé d'écriture** est-elle toujours valide ? (révoquée par un attaquant ?)
- le **projet** est-il toujours « 1 · Détection d'opportunités » ? (saboté ?)
- le **nombre d'opportunités** a-t-il **chuté** d'un coup ? (base vidée ?)

À chaque passage il prend aussi un **backup** (résilience). En cas d'anomalie il **alerte** :
ligne ALERTE en clair, notification macOS, et une ligne JSON dans data/logs/watchdog-*.jsonl.

Il ne *répare* rien tout seul (recréer une clé ou se reconnecter au dashboard demande un
humain) : il **détecte vite** pour qu'on réagisse — et la copie est toujours fraîche.

Usage :
    python scripts/watchdog_e4.py                 # un seul contrôle
    python scripts/watchdog_e4.py --loop 300      # en continu, toutes les 300 s
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from backup_e4 import do_backup, load_env  # même dossier (scripts/)

EXPECTED_PROJECT = 1
WIPE_DROP = 5  # une baisse de plus de 5 opportunités = soupçon de vidage
UA = "AgentVeilleur/watchdog"
STATE_FILE = Path("data/watchdog_state.json")
LOG_DIR = Path("data/logs")

MSG_KEY = (
    "CLÉ D'ÉCRITURE RÉVOQUÉE ou invalide : l'agent ne peut plus écrire. "
    "Recrée une clé (dashboard → Clés API) et mets à jour .env + le secret GitHub."
)
MSG_PROJECT = (
    "PROJET CHANGÉ (={project}, attendu {expected}) : sabotage probable. "
    "Remets « 1 · Détection d'opportunités » (dashboard → Projet de l'équipe)."
)
MSG_WIPE = (
    "CHUTE DES OPPORTUNITÉS ({before} → {after}) : base peut-être vidée. "
    "Restaure avec : python scripts/restore_e4.py"
)


@dataclass
class Observation:
    key_ok: bool
    project: int | None
    opportunities: int | None


def observe(env: dict[str, str]) -> Observation:
    base = env.get("VEILLEUR_EQUIPE_API_URL", "https://e4.dia3.certif.academy/api/v1").rstrip("/")
    key = env.get("VEILLEUR_EQUIPE_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}", "User-Agent": UA, "Accept": "application/json"}
    project: int | None = None
    key_ok = False
    opps: int | None = None
    with httpx.Client(base_url=base, headers=headers, timeout=20) as c:
        with contextlib.suppress(httpx.HTTPError, ValueError, KeyError):
            health = c.get("/health").json()
            project = int((health.get("projet") or {}).get("numero") or 0) or None
        key_ok = c.get("/me").status_code == 200
        if key_ok:
            with contextlib.suppress(httpx.HTTPError, ValueError, KeyError):
                meta = c.get("/opportunites", params={"par_page": 1}).json().get("meta") or {}
                opps = int(meta.get("total") or 0)
    return Observation(key_ok, project, opps)


def alarms(obs: Observation, prev: dict) -> list[str]:
    out: list[str] = []
    if not obs.key_ok:
        out.append(MSG_KEY)
    if obs.project is not None and obs.project != EXPECTED_PROJECT:
        out.append(MSG_PROJECT.format(project=obs.project, expected=EXPECTED_PROJECT))
    prev_opps = prev.get("opportunities")
    if (
        obs.key_ok
        and obs.opportunities is not None
        and isinstance(prev_opps, int)
        and obs.opportunities < prev_opps - WIPE_DROP
    ):
        out.append(MSG_WIPE.format(before=prev_opps, after=obs.opportunities))
    return out


def notify(title: str, message: str) -> None:
    """Notification macOS (best-effort : ignorée ailleurs)."""
    script = f"display notification {json.dumps(message)} with title {json.dumps(title)}"
    with contextlib.suppress(FileNotFoundError, subprocess.SubprocessError):
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)


def record(event: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    with (LOG_DIR / f"watchdog-{day}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def check_once(env: dict[str, str]) -> bool:
    """Un contrôle : observe, alerte, sauvegarde. Renvoie True si tout va bien."""
    prev: dict = {}
    if STATE_FILE.exists():
        with contextlib.suppress(ValueError):
            prev = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    obs = observe(env)
    found = alarms(obs, prev)
    ts = datetime.now(UTC).isoformat()[:19]

    backup = None
    if obs.key_ok:
        try:
            backup = do_backup(env)
        except httpx.HTTPError as exc:
            found.append(f"BACKUP ÉCHOUÉ : {exc}")

    if found:
        print(f"[{ts}] 🚨 ALERTE", flush=True)
        for a in found:
            print(f"   - {a}", flush=True)
        notify("Veilleur — alerte sécurité", found[0])
    else:
        suffix = f" | backup {backup}" if backup else ""
        print(
            f"[{ts}] ✅ OK — clé valide, projet {obs.project}, "
            f"{obs.opportunities} opportunités{suffix}",
            flush=True,
        )

    state = {
        "ts": ts,
        "key_ok": obs.key_ok,
        "project": obs.project,
        "opportunities": obs.opportunities,
    }
    record({**state, "alarms": found})
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return not found


def main() -> int:
    env = load_env()
    if not env.get("VEILLEUR_EQUIPE_API_KEY"):
        print("VEILLEUR_EQUIPE_API_KEY manquante", flush=True)
        return 1
    interval = 0
    if len(sys.argv) > 2 and sys.argv[1] == "--loop":
        interval = max(60, int(sys.argv[2]))
    if not interval:
        return 0 if check_once(env) else 2
    print(f"watchdog démarré (contrôle toutes les {interval}s)", flush=True)
    while True:
        try:
            check_once(env)
        except Exception as exc:
            print(f"[watchdog] erreur ignorée : {exc!r}", flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
