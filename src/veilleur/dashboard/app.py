"""Dashboard « salle de contrôle » : FastAPI + Jinja2 + HTMX + Chart.js + SSE.

- page unique, panneaux chargés et rafraîchis par HTMX ;
- flux en direct par Server-Sent Events, alimenté par le journal de confiance ;
- gestion des thématiques et entités : actions humaines, validées puis envoyées à l'API.

Sécurité : tout le contenu collecté est échappé par Jinja2 (autoescape) ; les
actions d'écriture exigent l'en-tête ``HX-Request`` (impossible à poser depuis un
formulaire d'un autre site sans pré-vol CORS) ; écoute sur 127.0.0.1 par défaut.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from veilleur import __version__
from veilleur.api_client import ApiError
from veilleur.dashboard.data import DashboardData, FeedFilters, JournalTail
from veilleur.domain import (
    EntityCreate,
    EntityUpdate,
    OpportunityType,
    ThemeCreate,
    ThemeUpdate,
)

HERE = Path(__file__).parent
TYPE_LABELS = {
    "scheduled_event": "Événement",
    "anniversary": "Anniversaire",
    "hot_news": "Actu chaude",
    "human_story": "Histoire humaine",
    "trend": "Tendance",
    "highlight_day": "Journée clé",
}
REASON_LABELS = {
    "ambiguous": "Information floue",
    "contradictory": "Sources contradictoires",
    "missing_info": "Information manquante",
    "unverified_source": "Source non vérifiée",
}
RUN_LABELS = {
    "completed": "terminé",
    "resumed": "repris après crash",
    "failed": "échec",
    "abandoned": "abandonné",
    "running": "en cours",
}
LIVE_EVENTS = {
    "opportunity",
    "question",
    "security_quarantine",
    "source_collected",
    "run_started",
    "run_finished",
    "run_failed",
    "run_resumed",
}


class RunTrigger:
    """Lance un run à la demande, dans un thread, un seul à la fois."""

    def __init__(self, run: Callable[[], str]) -> None:
        self._run = run
        self._lock = threading.Lock()
        self.last_message = ""

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def start(self) -> bool:
        if not self._lock.acquire(blocking=False):
            return False

        def target() -> None:
            try:
                self.last_message = self._run()
            except Exception as exc:  # affiché dans le dashboard, jamais silencieux
                self.last_message = f"échec : {exc}"
            finally:
                self._lock.release()

        threading.Thread(target=target, name="veilleur-run", daemon=True).start()
        return True


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]


def _ago(value: Any) -> str:
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    seconds = (datetime.now(UTC) - when.astimezone(UTC)).total_seconds()
    if seconds < 60:
        return "à l'instant"
    if seconds < 3600:
        return f"il y a {int(seconds // 60)} min"
    if seconds < 86400:
        return f"il y a {int(seconds // 3600)} h"
    return f"il y a {int(seconds // 86400)} j"


def filters_from(
    theme: str | None = None,
    type: str | None = None,
    min_score: int = 0,
    sensitive: str | None = None,
    q: str | None = None,
) -> FeedFilters:
    return FeedFilters(
        theme=theme or None,
        type=type if type in TYPE_LABELS else None,
        min_score=max(0, min(100, min_score)),
        sensitive=sensitive if sensitive in ("only", "hide") else None,
        q=(q or "").strip()[:80] or None,
    )


def create_app(
    data: DashboardData,
    *,
    run_trigger: RunTrigger | None = None,
    poll_interval_s: float = 1.0,
    readonly: bool = False,
    token: str | None = None,
) -> FastAPI:
    app = FastAPI(title="Agent veilleur — dashboard", version=__version__, docs_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    env = templates.env
    env.globals.update(
        TYPE_LABELS=TYPE_LABELS,
        REASON_LABELS=REASON_LABELS,
        RUN_LABELS=RUN_LABELS,
        version=__version__,
    )
    env.filters["ago"] = _ago
    env.filters["tojson_compact"] = lambda v: json.dumps(v, ensure_ascii=False, default=str)

    def render(request: Request, name: str, **context: Any) -> HTMLResponse:
        return templates.TemplateResponse(request, name, context)

    # ─── Pages et panneaux ───

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return render(
            request,
            "index.html",
            themes=data.themes(),
            types=[t.value for t in OpportunityType],
            can_run=run_trigger is not None and not readonly,
            can_admin=not readonly,
        )

    @app.get("/partials/kpis", response_class=HTMLResponse)
    def kpis(request: Request) -> HTMLResponse:
        return render(request, "partials/kpis.html", o=data.overview())

    @app.get("/partials/feed", response_class=HTMLResponse)
    def feed(
        request: Request, filters: Annotated[FeedFilters, Depends(filters_from)]
    ) -> HTMLResponse:
        themes = {t.id: t for t in data.themes(include_inactive=True)}
        return render(
            request,
            "partials/feed.html",
            items=data.opportunities(filters),
            themes=themes,
            filters=filters,
        )

    @app.get("/partials/questions", response_class=HTMLResponse)
    def questions(request: Request) -> HTMLResponse:
        return render(request, "partials/questions.html", questions=data.questions())

    @app.get("/partials/security", response_class=HTMLResponse)
    def security(request: Request) -> HTMLResponse:
        return render(
            request,
            "partials/security.html",
            events=data.security_events(),
            denied=data.denied_sources(),
            signals=data.security_signals(),
        )

    @app.get("/partials/sources", response_class=HTMLResponse)
    def sources(request: Request) -> HTMLResponse:
        return render(request, "partials/sources.html", sources=data.sources())

    @app.get("/partials/runs", response_class=HTMLResponse)
    def runs(request: Request) -> HTMLResponse:
        return render(
            request,
            "partials/runs.html",
            runs=data.runs(),
            busy=run_trigger.busy if run_trigger else False,
            message=run_trigger.last_message if run_trigger else "",
        )

    @app.get("/partials/live", response_class=HTMLResponse)
    def live(request: Request) -> HTMLResponse:
        return render(request, "partials/live.html", events=data.live_events())

    @app.get("/partials/admin", response_class=HTMLResponse)
    def admin(request: Request, error: str | None = None) -> HTMLResponse:
        return render(
            request, "partials/admin.html", admin=data.admin(), error=error, readonly=readonly
        )

    @app.get("/api/costs")
    def costs() -> JSONResponse:
        return JSONResponse([asdict(p) for p in data.costs()])

    @app.get("/api/funnel")
    def funnel() -> JSONResponse:
        return JSONResponse(data.funnel())

    @app.get("/api/field")
    def field(filters: Annotated[FeedFilters, Depends(filters_from)]) -> JSONResponse:
        """Opportunités du terrain 3D : mêmes filtres que le flux, champs utiles seulement.

        La surface suit la discipline filtrée ; le navigateur choisit le décor
        (pelouse, parquet…) et retombe sur un terrain générique pour un sport inconnu.
        """
        themes = {t.id: t for t in data.themes(include_inactive=True)}
        items = []
        for o in data.opportunities(filters):
            theme = themes.get(o.theme_id)
            source = o.sources[0]
            items.append(
                {
                    "id": o.id,
                    "title": o.title,
                    "type": o.type.value,
                    "type_label": TYPE_LABELS.get(o.type.value, o.type.value),
                    "score": o.score.total,
                    "explanation": o.score.explanation,
                    "sensitive": o.sensitive,
                    "sensitive_reason": o.sensitive_reason,
                    "theme": theme.slug if theme else None,
                    "theme_name": theme.name if theme else None,
                    "publisher": source.publisher,
                    "url": str(source.url),
                    "sources": len(o.sources),
                    "event_date": o.event_date.isoformat() if o.event_date else None,
                }
            )
        return JSONResponse({"surface": filters.theme or "all", "items": items})

    @app.get("/api/graph")
    def graph(filters: Annotated[FeedFilters, Depends(filters_from)]) -> JSONResponse:
        """Graphe 3D des entités (clubs, joueurs, compétitions), mêmes filtres que le flux."""
        return JSONResponse(data.graph(filters))

    # ─── Flux en direct (SSE) ───

    @app.get("/events")
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            tail = JournalTail(data.journal)
            yield "retry: 3000\n\n"
            idle = 0.0
            while not await request.is_disconnected():
                for record in tail.poll():
                    name = record.get("event")
                    if name in LIVE_EVENTS:
                        payload = json.dumps(record, ensure_ascii=False, default=str)
                        yield f"event: {name}\ndata: {payload}\n\n"
                        idle = 0.0
                await asyncio.sleep(poll_interval_s)
                idle += poll_interval_s
                if idle >= 15:  # garde la connexion ouverte derrière les proxys
                    yield ": ping\n\n"
                    idle = 0.0

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ─── Actions humaines ───

    def admin_after(request: Request, action: Callable[[], object]) -> HTMLResponse:
        error = None
        try:
            action()
        except ValidationError as exc:
            first = exc.errors()[0]
            error = f"Saisie invalide : {'.'.join(map(str, first['loc']))} — {first['msg']}"
        except ApiError as exc:
            error = f"Refus de l'API : {exc}"
        response = render(request, "partials/admin.html", admin=data.admin(), error=error)
        if error is None:
            response.headers["HX-Trigger"] = "themes-changed"
        return response

    def require_write(
        hx_request: Annotated[str | None, Header()] = None,
        x_dashboard_token: Annotated[str | None, Header()] = None,
    ) -> None:
        # CSRF : l'écriture vient du dashboard (HTMX). Si un jeton est configuré, il est exigé
        # (comparaison à temps constant), ce qui permet un accès distant maîtrisé.
        if hx_request != "true":
            raise HTTPException(403, "action réservée au dashboard")
        if token is not None and not (
            x_dashboard_token and hmac.compare_digest(x_dashboard_token, token)
        ):
            raise HTTPException(401, "jeton du dashboard manquant ou invalide")

    if readonly:
        # Démo publique sûre : aucune route d'écriture n'existe (ni admin, ni lancement de run).
        return app

    guard = [Depends(require_write)]

    @app.post("/admin/themes", response_class=HTMLResponse, dependencies=guard)
    def create_theme(
        request: Request,
        slug: Annotated[str, Form()],
        name: Annotated[str, Form()],
        keywords: Annotated[str, Form()] = "",
    ) -> HTMLResponse:
        return admin_after(
            request,
            lambda: data.api.create_theme(
                ThemeCreate(slug=slug.strip().lower(), name=name, keywords=_split(keywords))
            ),
        )

    @app.post("/admin/themes/{theme_id}/toggle", response_class=HTMLResponse, dependencies=guard)
    def toggle_theme(
        request: Request, theme_id: int, active: Annotated[bool, Form()]
    ) -> HTMLResponse:
        return admin_after(
            request, lambda: data.api.update_theme(theme_id, ThemeUpdate(active=active))
        )

    @app.post("/admin/entities", response_class=HTMLResponse, dependencies=guard)
    def create_entity(
        request: Request,
        theme_id: Annotated[int, Form()],
        name: Annotated[str, Form()],
        type: Annotated[str, Form()],
        aliases: Annotated[str, Form()] = "",
    ) -> HTMLResponse:
        return admin_after(
            request,
            lambda: data.api.create_entity(
                EntityCreate(
                    theme_id=theme_id,
                    name=name,
                    type=type.strip().lower(),
                    aliases=_split(aliases),
                )
            ),
        )

    @app.post("/admin/entities/{entity_id}/toggle", response_class=HTMLResponse, dependencies=guard)
    def toggle_entity(
        request: Request, entity_id: int, active: Annotated[bool, Form()]
    ) -> HTMLResponse:
        return admin_after(
            request, lambda: data.api.update_entity(entity_id, EntityUpdate(active=active))
        )

    @app.post("/runs", response_class=HTMLResponse, dependencies=guard)
    def run_now(request: Request) -> HTMLResponse:
        if run_trigger is None:
            raise HTTPException(404, "lancement manuel désactivé")
        started = run_trigger.start()
        return render(
            request,
            "partials/runs.html",
            runs=data.runs(),
            busy=True,
            message="run lancé…" if started else "un run est déjà en cours",
        )

    return app
