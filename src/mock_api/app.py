"""Serveur FastAPI simulant l'API pédagogique de la base d'opportunités.

Lancement : ``veilleur-mock`` (ou ``python -m mock_api``), documentation sur ``/docs``.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from mock_api.schemas import (
    EntityIn,
    EntityOut,
    EntityPatch,
    ErrorOut,
    OpportunityIn,
    OpportunityOut,
    QuestionIn,
    QuestionOut,
    ThemeIn,
    ThemeOut,
    ThemePatch,
    WriteAck,
)
from mock_api.storage import DuplicateKeyError, Storage

API_TITLE = "Mock — API base d'opportunités"


def _storage(request: Request) -> Storage:
    return request.app.state.storage  # type: ignore[no-any-return]


StorageDep = Annotated[Storage, Depends(_storage)]


def load_seed(storage: Storage) -> None:
    """Charge un jeu de données de démonstration (football) si la base est vide."""
    if not storage.is_empty():
        return
    seed = json.loads(resources.files("mock_api").joinpath("seed.json").read_text("utf-8"))
    slug_to_id: dict[str, int] = {}
    for theme in seed["themes"]:
        slug_to_id[theme["slug"]] = storage.create_theme(ThemeIn(**theme).model_dump())
    for entity in seed["entities"]:
        theme_slug = entity.pop("theme")
        payload = EntityIn(theme_id=slug_to_id[theme_slug], **entity)
        storage.create_entity(payload.model_dump())


def create_app(
    db_path: str | Path | None = None,
    api_key: str | None = None,
    seed: bool | None = None,
) -> FastAPI:
    db_path = db_path or os.getenv("MOCK_API_DB_PATH", "data/mock_api.sqlite3")
    api_key = api_key or os.getenv("MOCK_API_KEY", "dev-key-change-me")
    if seed is None:
        seed = os.getenv("MOCK_API_SEED", "true").lower() in {"1", "true", "yes"}

    storage = Storage(db_path)
    if seed:
        load_seed(storage)

    app = FastAPI(
        title=API_TITLE,
        version="1.0.0",
        description=(
            "Simulation de l'API fournie par l'équipe pédagogique. "
            "Authentification par en-tête `X-API-Key`."
        ),
        responses={401: {"model": ErrorOut}},
    )
    app.state.storage = storage

    def require_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
        if x_api_key is None or not secrets.compare_digest(x_api_key, api_key):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "clé API invalide ou absente")

    auth = [Depends(require_key)]

    @app.get("/health", tags=["système"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ─── Thématiques ───

    @app.get("/themes", response_model=list[ThemeOut], dependencies=auth, tags=["thématiques"])
    def list_themes(db: StorageDep, active: bool | None = None) -> list[dict[str, Any]]:
        return db.list_themes(active)

    @app.post(
        "/themes",
        response_model=ThemeOut,
        status_code=201,
        dependencies=auth,
        tags=["thématiques"],
        responses={409: {"model": ErrorOut}},
    )
    def create_theme(payload: ThemeIn, db: StorageDep) -> dict[str, Any]:
        try:
            theme_id = db.create_theme(payload.model_dump())
        except DuplicateKeyError as exc:
            raise HTTPException(409, f"slug déjà utilisé (id={exc.existing_id})") from exc
        return {"id": theme_id, **payload.model_dump()}

    @app.patch(
        "/themes/{theme_id}", response_model=ThemeOut, dependencies=auth, tags=["thématiques"]
    )
    def patch_theme(theme_id: int, payload: ThemePatch, db: StorageDep) -> dict[str, Any]:
        updated = db.update_theme(theme_id, payload.model_dump(exclude_none=True))
        if updated is None:
            raise HTTPException(404, "thématique introuvable")
        return updated

    # ─── Entités ───

    @app.get("/entities", response_model=list[EntityOut], dependencies=auth, tags=["entités"])
    def list_entities(
        db: StorageDep, theme_id: int | None = None, active: bool | None = None
    ) -> list[dict[str, Any]]:
        return db.list_entities(theme_id, active)

    @app.post(
        "/entities", response_model=EntityOut, status_code=201, dependencies=auth, tags=["entités"]
    )
    def create_entity(payload: EntityIn, db: StorageDep) -> dict[str, Any]:
        if db.get_theme(payload.theme_id) is None:
            raise HTTPException(422, "theme_id inconnu")
        entity_id = db.create_entity(payload.model_dump())
        return {"id": entity_id, **payload.model_dump()}

    @app.patch(
        "/entities/{entity_id}", response_model=EntityOut, dependencies=auth, tags=["entités"]
    )
    def patch_entity(entity_id: int, payload: EntityPatch, db: StorageDep) -> dict[str, Any]:
        updated = db.update_entity(entity_id, payload.model_dump(exclude_none=True))
        if updated is None:
            raise HTTPException(404, "entité introuvable")
        return updated

    # ─── Opportunités ───

    @app.post(
        "/opportunities",
        response_model=WriteAck,
        status_code=201,
        dependencies=auth,
        tags=["opportunités"],
        responses={409: {"model": WriteAck, "description": "clé d'idempotence déjà connue"}},
    )
    def create_opportunity(payload: OpportunityIn, db: StorageDep) -> Any:
        if db.get_theme(payload.theme_id) is None:
            raise HTTPException(422, "theme_id inconnu")
        data = payload.model_dump(mode="json")
        data.update(status="new", created_at=datetime.now(UTC).isoformat())
        try:
            new_id = db.create_opportunity(data)
        except DuplicateKeyError as exc:
            return JSONResponse(
                status_code=409, content={"id": exc.existing_id, "status": "duplicate"}
            )
        return {"id": new_id, "status": "created"}

    @app.get(
        "/opportunities",
        response_model=list[OpportunityOut],
        dependencies=auth,
        tags=["opportunités"],
    )
    def list_opportunities(
        db: StorageDep,
        theme_id: int | None = None,
        since: AwareDatetime | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[dict[str, Any]]:
        since_iso = since.astimezone(UTC).isoformat() if since else None
        return db.list_opportunities(theme_id, since_iso, limit)

    @app.get(
        "/opportunities/{opportunity_id}",
        response_model=OpportunityOut,
        dependencies=auth,
        tags=["opportunités"],
    )
    def get_opportunity(opportunity_id: int, db: StorageDep) -> dict[str, Any]:
        found = db.get_opportunity(opportunity_id)
        if found is None:
            raise HTTPException(404, "opportunité introuvable")
        return found

    # ─── Questions ───

    @app.post(
        "/questions",
        response_model=WriteAck,
        status_code=201,
        dependencies=auth,
        tags=["questions"],
        responses={409: {"model": WriteAck}},
    )
    def create_question(payload: QuestionIn, db: StorageDep) -> Any:
        data = payload.model_dump(mode="json")
        data["status"] = "open"
        try:
            new_id = db.create_question(data)
        except DuplicateKeyError as exc:
            return JSONResponse(
                status_code=409, content={"id": exc.existing_id, "status": "duplicate"}
            )
        return {"id": new_id, "status": "created"}

    @app.get("/questions", response_model=list[QuestionOut], dependencies=auth, tags=["questions"])
    def list_questions(db: StorageDep, status: str | None = None) -> list[dict[str, Any]]:
        return db.list_questions(status)

    return app
