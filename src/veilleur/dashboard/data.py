"""Données du dashboard : API (opportunités, questions, thématiques), point de reprise
SQLite (runs, coûts) et journal de confiance (sécurité, sources, flux en direct).

Lecture seule, sauf la gestion des thématiques et entités : des actions humaines,
envoyées à l'API après validation Pydantic.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

from veilleur.api_client import ApiError, OpportunityStore
from veilleur.domain import Entity, Opportunity, Question, Theme
from veilleur.runtime import RunRecord, StateStore

# Entonnoir de sobriété : portes successives et sort de chaque article.
FUNNEL_GATES = ("Collecte", "Sécurité", "Fraîcheur", "Doublons", "Pertinence", "LLM", "Base")
FUNNEL_FATES = (  # clé, libellé, porte où l'article sort, animation
    ("quarantine", "piégés : quarantaine", 1, "quarantine"),
    ("stale", "trop anciens ou incomplets", 2, "fall"),
    ("merged", "doublons fusionnés", 3, "merge"),
    ("seen", "déjà traités", 4, "fade"),
    ("offtopic", "hors sujet", 4, "fall"),
    ("weak", "score trop faible", 4, "fall"),
    ("deferred", "reportés (quota LLM)", 5, "wait"),
    ("question", "questions à un humain", 5, "question"),
    ("dropped", "écartés par le LLM", 5, "fall"),
    ("known", "déjà en base", 6, "fade"),
    ("created", "opportunités créées", 6, "arrive"),
)


def _fate(reason: str) -> str:
    stage = reason.split(":", 1)[0]
    if stage == "security":
        return "quarantine"
    if stage == "historique":
        return "seen"
    if stage == "prefilter":
        return "offtopic"
    if stage == "scoring":
        return "weak"
    if stage == "llm":
        if "reporté" in reason:
            return "deferred"
        if "question" in reason:
            return "question"
        return "dropped"
    return "stale"  # normalisation : trop ancien, sans date, événement passé…


# ─── Journal de confiance ────────────────────────────────────────


class JournalReader:
    """Lit les fichiers ``trust-AAAA-MM-JJ.jsonl`` (les plus récents d'abord)."""

    def __init__(self, logs_dir: Path) -> None:
        self._dir = logs_dir

    def files(self, days: int = 7) -> list[Path]:
        if not self._dir.exists():
            return []
        return sorted(self._dir.glob("trust-*.jsonl"), reverse=True)[:days]

    def events(self, *names: str, days: int = 7, limit: int = 500) -> list[dict[str, Any]]:
        """Événements les plus récents d'abord, filtrés par nom."""
        found: list[dict[str, Any]] = []
        for path in self.files(days):
            for record in reversed(list(_read_lines(path))):
                if not names or record.get("event") in names:
                    found.append(record)
                    if len(found) >= limit:
                        return found
        return found

    def latest_file(self) -> Path | None:
        files = self.files(1)
        return files[0] if files else None


def _read_lines(path: Path, start: int = 0) -> Iterator[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            fh.seek(start)
            for line in fh:
                if line.strip():
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue  # ligne partielle (écriture en cours)
    except OSError:
        return


class JournalTail:
    """Suit le fichier du jour et renvoie les nouvelles lignes (flux SSE)."""

    def __init__(self, reader: JournalReader) -> None:
        self._reader = reader
        self._path = reader.latest_file()
        self._offset = self._path.stat().st_size if self._path else 0

    def poll(self) -> list[dict[str, Any]]:
        latest = self._reader.latest_file()
        if latest is None:
            return []
        if latest != self._path:  # changement de jour : nouveau fichier
            self._path, self._offset = latest, 0
        size = latest.stat().st_size
        if size < self._offset:  # fichier recréé
            self._offset = 0
        if size == self._offset:
            return []
        with latest.open("r", encoding="utf-8") as fh:
            fh.seek(self._offset)
            chunk = fh.read()
        complete, _, _partial = chunk.rpartition("\n")
        self._offset += len(complete.encode("utf-8")) + (1 if complete else 0)
        records = []
        for line in complete.splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
        return records


# ─── Vues agrégées ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FeedFilters:
    theme: str | None = None
    type: str | None = None
    min_score: int = 0
    sensitive: str | None = None  # "only" | "hide" | None
    q: str | None = None

    @property
    def active(self) -> bool:
        return any([self.theme, self.type, self.min_score, self.sensitive, self.q])


@dataclass(slots=True)
class Overview:
    api_ok: bool
    opportunities_24h: int = 0
    sensitive_24h: int = 0
    open_questions: int = 0
    runs_24h: int = 0
    cost_24h: float = 0.0
    tokens_24h: int = 0
    savings_ratio: float | None = None
    quarantined_24h: int = 0
    last_run: RunRecord | None = None
    themes_active: int = 0
    entities_active: int = 0


@dataclass(slots=True)
class SourceHealth:
    source_id: str
    kind: str
    items: int
    status: str  # ok | denied | skipped | error | silent
    detail: str
    seen_at: str


@dataclass(slots=True)
class CostPoint:
    label: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_tokens: int
    saved_tokens: int


@dataclass(slots=True)
class AdminTheme:
    theme: Theme
    entities: list[Entity] = field(default_factory=list)


class DashboardData:
    def __init__(self, api: OpportunityStore, state: StateStore, journal: JournalReader) -> None:
        self.api = api
        self.state = state
        self.journal = journal

    # ─── Thématiques ───

    def themes(self, *, include_inactive: bool = False) -> list[Theme]:
        try:
            return self.api.list_themes(active_only=not include_inactive)
        except ApiError:
            return []

    def admin(self) -> list[AdminTheme]:
        themes = self.themes(include_inactive=True)
        try:
            entities = self.api.list_entities(active_only=False)
        except ApiError:
            entities = []
        by_theme: dict[int, list[Entity]] = {}
        for entity in entities:
            by_theme.setdefault(entity.theme_id, []).append(entity)
        return [
            AdminTheme(t, sorted(by_theme.get(t.id, []), key=lambda e: (not e.active, e.name)))
            for t in sorted(themes, key=lambda t: (not t.active, t.name))
        ]

    # ─── Opportunités ───

    def opportunities(self, filters: FeedFilters, limit: int = 60) -> list[Opportunity]:
        themes = {t.slug: t.id for t in self.themes(include_inactive=True)}
        theme_id = themes.get(filters.theme) if filters.theme else None
        if filters.theme and theme_id is None:
            return []
        try:
            items = self.api.list_opportunities(theme_id=theme_id, limit=500)
        except ApiError:
            return []
        needle = (filters.q or "").casefold().strip()
        selected = [
            o
            for o in items
            if (not filters.type or o.type.value == filters.type)
            and o.score.total >= filters.min_score
            and not (filters.sensitive == "only" and not o.sensitive)
            and not (filters.sensitive == "hide" and o.sensitive)
            and (not needle or needle in f"{o.title} {o.summary}".casefold())
        ]
        selected.sort(key=lambda o: o.detected_at, reverse=True)
        return selected[:limit]

    def questions(self) -> list[Question]:
        try:
            questions = self.api.list_questions()
        except ApiError:
            return []
        return sorted(questions, key=lambda q: (q.status != "open", -q.created_at.timestamp()))

    # ─── Vue d'ensemble ───

    def overview(self, now: datetime | None = None) -> Overview:
        now = now or datetime.now(UTC)
        since = now - timedelta(hours=24)
        api_ok = self.api.health()
        view = Overview(api_ok=api_ok)
        if api_ok:
            try:
                recent = [
                    o for o in self.api.list_opportunities(limit=500) if o.detected_at >= since
                ]
                view.opportunities_24h = len(recent)
                view.sensitive_24h = sum(o.sensitive for o in recent)
                view.open_questions = sum(q.status == "open" for q in self.api.list_questions())
                themes = self.api.list_themes()
                view.themes_active = len(themes)
                view.entities_active = len(self.api.list_entities())
            except ApiError:
                view.api_ok = False

        runs = [r for r in self.state.recent_runs(200) if r.started_at >= since]
        view.runs_24h = len(runs)
        view.last_run = next(iter(self.state.recent_runs(1)), None)
        naive = saved = 0
        for run in runs:
            llm = run.summary.get("llm") or {}
            tokens = llm.get("tokens") or {}
            view.cost_24h += float(llm.get("cost_usd") or 0)
            view.tokens_24h += int(tokens.get("total") or 0)
            naive += int(tokens.get("naive_input_estimate") or 0)
            saved += int(tokens.get("saved") or 0)
            view.quarantined_24h += int(run.summary.get("security_events") or 0)
        if naive:
            view.savings_ratio = saved / naive
        return view

    # ─── Runs et coûts ───

    def funnel(self) -> dict[str, Any] | None:
        """Devenir de chaque article du dernier run réel : de la collecte à la base.

        Chaque article reçoit un sort (quarantaine, doublon, hors sujet…) tiré du
        résumé du run ; la somme des sorts vaut toujours le nombre d'articles collectés.
        Les doublons fusionnés absorbent l'écart entre articles et sujets regroupés.
        """
        run = next(
            (
                r
                for r in self.state.recent_runs(30)
                if not r.dry_run
                and r.status in ("completed", "resumed")
                and r.summary.get("funnel")
            ),
            None,
        )
        if run is None:
            return None
        summary = run.summary
        funnel = summary["funnel"]
        collected = int(funnel.get("collected", 0))
        counts: Counter[str] = Counter()
        for reason, count in (summary.get("rejections") or {}).items():
            counts[_fate(reason)] += int(count)
        counts["known"] += int(summary.get("duplicates") or 0)
        counts["created"] += int(summary.get("created") or 0)
        counts["merged"] = max(0, collected - sum(counts.values()))
        llm = summary.get("llm") or {}
        tokens = llm.get("tokens") or {}
        naive = tokens.get("naive_input_estimate") or 0
        return {
            "run_id": run.run_id,
            "label": f"{run.started_at:%d/%m %H:%M}",
            "collected": collected,
            "gates": list(FUNNEL_GATES),
            "groups": [
                {"key": key, "label": label, "gate": gate, "fate": fate, "count": counts[key]}
                for key, label, gate, fate in FUNNEL_FATES
                if counts[key]
            ],
            "llm": {
                "sent": int(llm.get("items_sent") or 0),
                "cached": int(llm.get("items_from_cache") or 0),
                "cost_usd": float(llm.get("cost_usd") or 0),
                "saved_ratio": (tokens.get("saved") or 0) / naive if naive else None,
            },
        }

    def graph(self, filters: FeedFilters) -> dict[str, Any]:
        """Graphe des entités : un nœud par entité citée, un lien quand deux entités
        partagent une opportunité. Chaque entité est aussi rattachée à sa discipline,
        qui sert de point d'ancrage. Rien n'est déduit : tout vient des entity_ids."""
        opportunities = self.opportunities(filters, limit=500)
        try:
            entities = {e.id: e for e in self.api.list_entities(active_only=False)}
        except ApiError:
            entities = {}
        themes = {t.id: t for t in self.themes(include_inactive=True)}
        mentions: Counter[int] = Counter()
        best: dict[int, Opportunity] = {}
        pairs: Counter[tuple[int, int]] = Counter()
        for o in opportunities:
            ids = sorted({i for i in o.entity_ids if i in entities})
            for i in ids:
                mentions[i] += 1
                if i not in best or o.score.total > best[i].score.total:
                    best[i] = o
            pairs.update(combinations(ids, 2))

        nodes: list[dict[str, Any]] = []
        links: list[dict[str, Any]] = []
        hubs: Counter[int] = Counter()
        for i, count in mentions.items():
            entity, top = entities[i], best[i]
            hubs[entity.theme_id] += count
            nodes.append(
                {
                    "id": f"e{i}",
                    "name": entity.name,
                    "type": entity.type,
                    "theme": themes[entity.theme_id].slug if entity.theme_id in themes else None,
                    "count": count,
                    "best_score": top.score.total,
                    "headline": top.title,
                }
            )
            links.append({"source": f"t{entity.theme_id}", "target": f"e{i}", "kind": "theme"})
        for theme_id, count in hubs.items():
            theme = themes.get(theme_id)
            nodes.append(
                {
                    "id": f"t{theme_id}",
                    "name": theme.name if theme else f"discipline {theme_id}",
                    "type": "theme",
                    "theme": theme.slug if theme else None,
                    "count": count,
                }
            )
        for (a, b), weight in pairs.items():
            links.append({"source": f"e{a}", "target": f"e{b}", "kind": "shared", "weight": weight})
        return {"nodes": nodes, "links": links, "opportunities": len(opportunities)}

    def runs(self, limit: int = 30) -> list[RunRecord]:
        return self.state.recent_runs(limit)

    def costs(self, limit: int = 30) -> list[CostPoint]:
        points = []
        for run in reversed(self.state.recent_runs(limit)):
            llm = run.summary.get("llm") or {}
            tokens = llm.get("tokens") or {}
            points.append(
                CostPoint(
                    label=f"{run.started_at:%d/%m %H:%M}",
                    cost_usd=float(llm.get("cost_usd") or 0),
                    input_tokens=int(tokens.get("input") or 0),
                    output_tokens=int(tokens.get("output") or 0),
                    cache_tokens=int(tokens.get("cache_read") or 0),
                    saved_tokens=int(tokens.get("saved") or 0),
                )
            )
        return points

    # ─── Sécurité et sources ───

    def security_events(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.journal.events("security_quarantine", limit=limit)

    def denied_sources(self, limit: int = 20) -> list[dict[str, Any]]:
        denied: dict[str, dict[str, Any]] = {}
        for event in self.journal.events("source_collected", limit=300):
            for entry in event.get("denied") or []:
                denied.setdefault(
                    entry["url"], {**entry, "source_id": event["source_id"], "ts": event["ts"]}
                )
        return list(denied.values())[:limit]

    def security_signals(self) -> list[tuple[str, int]]:
        counter: Counter[str] = Counter()
        for event in self.security_events(limit=500):
            for part in str(event.get("signals", "")).split(","):
                name = part.strip().split(" ", 1)[0]
                if name:
                    counter[name] += 1
        return counter.most_common(8)

    def sources(self) -> list[SourceHealth]:
        latest: dict[str, SourceHealth] = {}
        for event in self.journal.events("source_collected", limit=400):
            source_id = event["source_id"]
            if source_id in latest:
                continue
            if event.get("denied"):
                status, detail = "denied", event["denied"][0]["reason"]
            elif event.get("skipped"):
                status, detail = "skipped", event["skipped"]
            elif event.get("errors"):
                status, detail = "error", event["errors"][0]
            elif not event.get("items"):
                status, detail = "silent", "aucun élément ce run"
            else:
                status, detail = "ok", f"{event['items']} élément(s)"
            latest[source_id] = SourceHealth(
                source_id,
                event.get("kind", "?"),
                int(event.get("items") or 0),
                status,
                detail,
                event["ts"],
            )
        order = {"denied": 0, "error": 1, "skipped": 2, "silent": 3, "ok": 4}
        return sorted(latest.values(), key=lambda s: (order[s.status], s.source_id))

    def live_events(self, limit: int = 40) -> list[dict[str, Any]]:
        return self.journal.events(
            "opportunity",
            "question",
            "security_quarantine",
            "run_finished",
            "run_failed",
            "run_resumed",
            limit=limit,
        )
