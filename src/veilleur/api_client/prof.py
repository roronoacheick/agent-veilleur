"""Client des API du prof : même interface que ``ApiClient`` (notre imitation).

- **App de référence** (clé de lecture) : thématiques et entités suivies. Lecture seule :
  on ne modifie pas le référentiel depuis l'agent ni depuis notre dashboard.
- **App de l'équipe** (clé d'écriture) : opportunités, questions et logs.

Règles de l'API respectées ici : une seule identité honnête (``User-Agent``), au plus
120 requêtes par minute et par clé (``Retry-After`` sur 429), listes paginées
(``par_page`` ≤ 200), erreurs au format ``{"erreur": {code, message, details}}``.

L'API du prof n'a pas de clé d'idempotence : on range la nôtre dans ``extra`` et on
relit les entrées existantes (supprimées comprises) avant la première écriture. Une
opportunité déjà connue n'est jamais envoyée deux fois, même après une coupure.

Une création qui échoue (délai dépassé, erreur 5xx) a pu être enregistrée malgré tout :
elle n'est jamais renvoyée à l'aveugle. On relit d'abord la base et on ne réessaie que si
la clé d'idempotence n'y est pas.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from veilleur import __version__
from veilleur.api_client import prof_mapping as m
from veilleur.api_client.client import WriteResult
from veilleur.api_client.errors import ApiRequestError, ApiResponseError, ApiUnavailableError
from veilleur.config.settings import Settings
from veilleur.domain.answers import Answers, answer_date, answer_url, answer_verdict
from veilleur.domain.charter import Charter
from veilleur.domain.models import (
    Entity,
    EntityCreate,
    EntityUpdate,
    Opportunity,
    OpportunityCreate,
    Question,
    QuestionCreate,
    Theme,
    ThemeCreate,
    ThemeUpdate,
)
from veilleur.llm.schemas import LlmCall

log = logging.getLogger(__name__)

_RETRYABLE = {500, 502, 503, 504}
PAGE_SIZE = 200
LOG_BATCH = 500  # la table logs accepte un tableau de 500 entrées au plus
WATCHED = ("thematiques", "entites", "sources")
CURSOR_ACTION = "curseur"
# Relectures après une écriture sans réponse, avant de réessayer (secondes).
WRITE_SETTLE_DELAYS = (2.0, 5.0, 10.0)
# Champs calculés par l'agent, mis à jour si l'entrée existe déjà ; jamais statut ni dates.
UPDATABLE_FIELDS = (
    "resume",
    "score",
    "score_justification",
    "sensibilite",
    "sensibilite_raison",
    "fiabilite",
    "sources",
)
READ_ONLY = (
    "Le référentiel (thématiques, entités) est géré dans l'app de référence du prof : "
    "il est en lecture seule pour l'agent et son dashboard."
)


class _Api:
    """Une API du prof (une URL, une clé) : nouvel essai, rythme, erreurs, pagination."""

    def __init__(
        self,
        base_url: str,
        key: str,
        *,
        user_agent: str,
        timeout_s: float,
        max_retries: int,
        per_minute: int = 120,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._headers = {
            "Authorization": f"Bearer {key}",
            "User-Agent": user_agent,
            "Accept": "application/json",
        }
        self._client = http_client or httpx.Client(base_url=base_url, timeout=timeout_s)
        self._owns = http_client is None
        self._max_retries = max_retries
        self._interval = 60.0 / per_minute
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9

    @property
    def max_retries(self) -> int:
        return self._max_retries

    def backoff(self, attempt: int) -> None:
        self._sleep(0.5 * 2**attempt)

    def wait(self, seconds: float) -> None:
        self._sleep(seconds)

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def _pace(self) -> None:
        wait = self._interval - (self._clock() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()

    def request(
        self, method: str, path: str, *, retry_unsafe: bool = True, **kwargs: Any
    ) -> httpx.Response:
        """``retry_unsafe=False`` : seul un 429 est réessayé (la requête n'a pas été traitée)."""
        error = ""
        for attempt in range(self._max_retries + 1):
            self._pace()
            try:
                response = self._client.request(method, path, headers=self._headers, **kwargs)
            except httpx.TransportError as exc:
                if not retry_unsafe:
                    raise ApiUnavailableError(f"{method} {path} en échec : {exc!r}") from exc
                error = repr(exc)
                self.backoff(attempt)
                continue
            if response.status_code == 429:
                error = "429 : trop de requêtes"
                retry = response.headers.get("retry-after", "")
                self._sleep(min(float(retry), 65.0) if retry.isdigit() else 2.0 * 2**attempt)
                continue
            if response.status_code in _RETRYABLE:
                error = f"HTTP {response.status_code}"
                if not retry_unsafe:
                    break
                self.backoff(attempt)
                continue
            return response
        raise ApiUnavailableError(f"{method} {path} en échec : {error}")

    @staticmethod
    def check(response: httpx.Response) -> Any:
        try:
            body = response.json()
        except ValueError as exc:
            if response.is_success:
                raise ApiResponseError(f"réponse non JSON sur {response.url}") from exc
            # Ex. 403 du serveur web (page HTML) : l'API n'a même pas été atteinte.
            raise ApiRequestError(response.status_code, response.text[:200]) from exc
        if response.is_success:
            return body
        err = body.get("erreur") if isinstance(body, dict) else None
        if isinstance(err, dict):
            details = err.get("details")
            detail = f"{err.get('code')} : {err.get('message')}" + (
                f" {details}" if details else ""
            )
        else:
            detail = str(body)[:300]
        raise ApiRequestError(response.status_code, detail)

    def get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        return self.check(self.request("GET", path, params=clean))

    def post(
        self, path: str, payload: dict[str, Any], *, retry_unsafe: bool = False
    ) -> dict[str, Any]:
        body = self.check(self.request("POST", path, json=payload, retry_unsafe=retry_unsafe))
        if not isinstance(body, dict) or "id" not in body:
            raise ApiResponseError(f"accusé d'écriture invalide sur {path}")
        return body

    def patch(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Modification partielle : rejouable sans risque (mêmes champs, même valeur)."""
        body = self.check(self.request("PATCH", path, json=payload))
        if not isinstance(body, dict):
            raise ApiResponseError(f"réponse de modification invalide sur {path}")
        return body

    def post_batch(self, path: str, payload: list[dict[str, Any]]) -> list[int]:
        """Envoi d'un tableau (lot) : réponse ``{"crees": n, "ids": [...]}``.

        Jamais renvoyé à l'aveugle : l'appelant relit la base avant un nouvel essai.
        """
        body = self.check(self.request("POST", path, json=payload, retry_unsafe=False))
        if not isinstance(body, dict) or not isinstance(body.get("ids"), list):
            raise ApiResponseError(f"accusé d'écriture par lot invalide sur {path}")
        return [int(i) for i in body["ids"]]

    def all(self, path: str, *, limit: int | None = None, **params: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self.get(path, page=page, par_page=PAGE_SIZE, **params)
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise ApiResponseError(f"liste attendue sur {path}")
            items.extend(body["data"])
            pages = int((body.get("meta") or {}).get("pages") or 1)
            if page >= pages or not body["data"] or (limit and len(items) >= limit):
                return items[:limit] if limit else items
            page += 1


def load_entity_facts(path: Path) -> dict[str, dict[str, Any]]:
    """Faits vérifiés (dates de fondation et leur source) par nom d'entité."""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    facts = data.get("facts") or {}
    return {str(name): dict(values) for name, values in facts.items()}


class ProfApiClient:
    """Lecture du référentiel dans l'app de référence, écritures dans l'app de l'équipe."""

    def __init__(
        self,
        reference: _Api,
        equipe: _Api,
        *,
        entity_facts: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._answered_facts: dict[int, dict[str, str]] = {}
        self._ref = reference
        self._eq = equipe
        self._facts = entity_facts or {}
        self._known: dict[str, dict[str, int]] = {}  # chemin → clé d'idempotence → id
        self._cycle = ""

    @classmethod
    def from_settings(cls, settings: Settings) -> ProfApiClient:
        if settings.reference_api_key is None or settings.equipe_api_key is None:
            raise ApiRequestError(
                401,
                "VEILLEUR_REFERENCE_API_KEY et VEILLEUR_EQUIPE_API_KEY sont requises "
                "dans .env en mode prof",
            )
        common: dict[str, Any] = {
            "user_agent": f"AgentVeilleur/{__version__}",
            "timeout_s": settings.api_timeout_s,
            "max_retries": settings.api_max_retries,
        }
        return cls(
            _Api(
                settings.reference_api_url,
                settings.reference_api_key.get_secret_value(),
                **common,
            ),
            _Api(settings.equipe_api_url, settings.equipe_api_key.get_secret_value(), **common),
            entity_facts=load_entity_facts(settings.entity_facts_file),
        )

    def close(self) -> None:
        self._ref.close()
        self._eq.close()

    def __enter__(self) -> ProfApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ─── Lecture ──────────────────────────────────────────────────

    def health(self) -> bool:
        try:
            self._eq.get("/me")
            self._ref.get("/me")
        except (ApiRequestError, ApiUnavailableError, ApiResponseError):
            return False
        return True

    def list_themes(self, *, active_only: bool = True) -> list[Theme]:
        themes = [m.theme_from_prof(t) for t in self._ref.all("/thematiques")]
        return [t for t in themes if t.active or not active_only]

    def load_charter(self) -> Charter:
        """Charte, profil et zones : relus à chaque cycle, jamais recopiés dans le code."""
        return m.charter_from_prof(
            self._ref.all("/charte"), self._ref.all("/profil"), self._ref.all("/zones")
        )

    def list_entities(
        self, theme_id: int | None = None, *, active_only: bool = True
    ) -> list[Entity]:
        rows = self._ref.all("/entites", thematique_id=theme_id)
        entities = [
            m.entity_from_prof(e, self._facts, self._answered_facts.get(e["id"])) for e in rows
        ]
        return [
            e
            for e in entities
            if (theme_id is None or e.theme_id == theme_id) and (e.active or not active_only)
        ]

    def list_opportunities(
        self, theme_id: int | None = None, since: Any = None, limit: int = 100
    ) -> list[Opportunity]:
        rows = self._eq.all(
            "/opportunites",
            limit=limit,
            thematique_id=theme_id,
            since=since.isoformat() if since else None,
        )
        return [o for o in map(m.opportunity_from_prof, rows) if o is not None]

    def read_answers(self) -> Answers:
        """Relit les questions auxquelles un humain a répondu et applique les réponses.

        Une réponse neuve (statut « repondue ») est appliquée puis la question est close, avec
        un log ``reponse_appliquee`` ; les questions closes sont relues à chaque cycle, car
        rien n'est gardé dans le conteneur. Une réponse inutilisable rouvre la question.
        """
        answers = Answers()
        for row in self._eq.all("/questions"):
            text = (row.get("reponse") or "").strip()
            subject = row.get("objet") or ""
            if not text or row.get("statut") not in ("repondue", "close"):
                continue
            fresh = row.get("statut") == "repondue"
            if subject.startswith("entites/") and "fondation" in (row.get("question") or ""):
                when, url = answer_date(text), answer_url(text)
                if when is None or url is None:
                    if fresh:
                        self._reopen(
                            row, "il faut une date exacte ET un lien https:// qui la prouve"
                        )
                    continue
                entity_id = int(subject.split("/", 1)[1])
                answers.facts[entity_id] = {"founded": when.isoformat(), "source_url": url}
                detail = f"date de fondation {when.isoformat()} retenue (source : {url})"
            elif subject.startswith("https://"):
                verdict = answer_verdict(text)
                if verdict is None:
                    if fresh:
                        self._reopen(row, "répondez « oui » (on garde) ou « non » (on écarte)")
                    continue
                (answers.approved if verdict else answers.refused).add(subject)
                detail = "article gardé" if verdict else "article écarté"
            else:
                detail = "réponse lue (aucune action automatique pour ce type de question)"
            if fresh:
                self._close_answered(row, detail)
                answers.applied += 1
        return answers

    def _close_answered(self, row: dict[str, Any], detail: str) -> None:
        self._eq.patch(f"/questions/{row['id']}", {"statut": "close"})
        self._log(
            m.write_log(
                self._cycle,
                "reponse_appliquee",
                f"questions/{row['id']}",
                f"Réponse humaine appliquée à ce cycle : {detail}. Question close.",
                [],
            )
        )

    def _reopen(self, row: dict[str, Any], missing: str) -> None:
        """Réponse inutilisable : l'agent n'invente pas, il redemande ce qui manque."""
        context = (row.get("contexte") or "").split(" ⟶ Réponse reçue")[0]
        self._eq.patch(
            f"/questions/{row['id']}",
            {
                "statut": "ouverte",
                "contexte": f"{context} ⟶ Réponse reçue (« {row.get('reponse')} ») mais "
                f"inutilisable : {missing}."[:3000],
            },
        )
        self._log(
            m.write_log(
                self._cycle,
                "question",
                f"questions/{row['id']}",
                f"Réponse inutilisable, question rouverte : {missing}.",
                [],
            )
        )

    def use_answers(self, answers: Answers) -> None:
        """Faits issus des réponses, ajoutés aux entités lues pendant ce cycle."""
        self._answered_facts = dict(answers.facts)

    def list_questions(self, status: str | None = None) -> list[Question]:
        questions = [q for q in map(m.question_from_prof, self._eq.all("/questions")) if q]
        return [q for q in questions if status is None or q.status == status]

    # ─── Nouveautés (since) ───────────────────────────────────────

    def changes_since(self, since: datetime | None) -> list[dict[str, Any]]:
        """Entrées du référentiel créées, modifiées ou supprimées depuis ``since``."""
        stamp = since.astimezone(UTC).isoformat() if since else None
        return [
            {**row, "_table": table}
            for table in WATCHED
            for row in self._ref.all(f"/{table}", since=stamp, inclure_supprimes=1)
        ]

    def load_cursor(self) -> dict[str, Any] | None:
        body = self._eq.get("/logs", action=CURSOR_ACTION, tri="-id", par_page=1)
        rows = body.get("data") if isinstance(body, dict) else None
        if not rows:
            return None
        cursor = (rows[0].get("extra") or {}).get("curseur")
        return cursor if isinstance(cursor, dict) else None

    def save_cursor(self, cursor: dict[str, Any], reason: str) -> None:
        self._log(m.cursor_log(self._cycle, cursor, reason))

    # ─── Écriture (idempotente) ───────────────────────────────────

    def set_cycle(self, run_id: str) -> None:
        """Nouveau cycle : on oublie ce qu'on croyait savoir et on relit l'app avant d'écrire.

        Rien d'important n'est gardé dans le conteneur : un autre agent, un humain ou un
        redémarrage ont pu changer la base depuis le cycle précédent.
        """
        self._cycle = run_id
        self._known.clear()

    def _known_keys(self, path: str) -> dict[str, int]:
        if path not in self._known:
            rows = self._eq.all(path, inclure_supprimes=1)
            kind = path.strip("/")
            self._known[path] = {m.key_of(r, kind): int(r["id"]) for r in rows}
        return self._known[path]

    def _in_app(self, path: str, key: str, payload: dict[str, Any]) -> int | None:
        """Recherche ciblée juste avant d'écrire (filtre exact sur le titre ou l'objet)."""
        kind = path.strip("/")
        field = "titre" if kind == "opportunites" else "objet"
        if not payload.get(field):
            return None
        rows = self._eq.all(path, inclure_supprimes=1, **{field: payload[field]})
        return next((int(r["id"]) for r in rows if m.key_of(r, kind) == key), None)

    def _written_meanwhile(self, path: str, key: str, payload: dict[str, Any]) -> int | None:
        """Après une écriture incertaine : le serveur a pu enregistrer sans répondre.

        On relit plusieurs fois en lui laissant le temps (cette nuit, une relecture
        immédiate a manqué une écriture tardive et créé un doublon).
        """
        for delay in WRITE_SETTLE_DELAYS:
            self._eq.wait(delay)
            found = self._in_app(path, key, payload)
            if found is None:
                self._known.pop(path, None)
                found = self._known_keys(path).get(key)
            if found is not None:
                return found
        return None

    def _create(self, path: str, key: str, payload: dict[str, Any]) -> WriteResult:
        known = self._known_keys(path)
        if key in known:
            return WriteResult(id=known[key], status="duplicate")
        existing = self._in_app(path, key, payload)  # écrite depuis la lecture du cycle ?
        if existing is not None:
            known[key] = existing
            return WriteResult(id=existing, status="duplicate")
        for attempt in range(self._eq.max_retries + 1):
            try:
                body = self._eq.post(path, payload)
                break
            except ApiUnavailableError as exc:
                if attempt == self._eq.max_retries:
                    raise
                log.warning(
                    "écriture incertaine sur %s, relecture avant nouvel essai : %s", path, exc
                )
                written = self._written_meanwhile(path, key, payload)
                if written is not None:
                    known[key] = written
                    return WriteResult(id=written, status="created")
        known[key] = int(body["id"])
        return WriteResult(id=int(body["id"]), status="created")

    def _update_if_changed(self, entry_id: int, payload: dict[str, Any]) -> WriteResult:
        """L'entrée existe déjà : on met à jour ce que l'agent a calculé, sans la recréer.

        Une entrée supprimée par un humain n'est jamais ressuscitée, et seuls les champs de
        l'agent (score, résumé, sources…) sont touchés : jamais le statut choisi par l'équipe.
        """
        try:
            current = self._eq.get(f"/opportunites/{entry_id}")
        except ApiRequestError as exc:
            if exc.status_code == 404:
                return WriteResult(id=entry_id, status="duplicate")
            raise
        if current.get("deleted_at"):
            return WriteResult(id=entry_id, status="duplicate")
        changes = {
            f: payload[f] for f in UPDATABLE_FIELDS if f in payload and current.get(f) != payload[f]
        }
        if not changes:
            return WriteResult(id=entry_id, status="duplicate")
        self._eq.patch(f"/opportunites/{entry_id}", changes)
        self._log(
            m.write_log(
                self._cycle,
                "mise_a_jour",
                f"opportunites/{entry_id}",
                "Déjà dans l'app : mise à jour au lieu d'un doublon ("
                + ", ".join(sorted(changes))
                + ").",
                payload.get("sources") or [],
            )
        )
        return WriteResult(id=entry_id, status="updated")

    def _log(self, payload: dict[str, Any]) -> None:
        self._send_logs([payload])

    def _send_logs(self, entries: list[dict[str, Any]]) -> None:
        """Envoie une entrée ou un lot de logs, sans jamais les enregistrer deux fois.

        Un log perdu ne doit jamais faire échouer l'écriture qu'il décrit. Comme pour les
        opportunités, un envoi qui échoue (délai dépassé, 5xx) a pu être enregistré quand
        même : chaque envoi porte une clé (``extra.cle_envoi``), et on relit la table avant de
        renvoyer. Sans cette relecture, un serveur lent double les logs, et donc les tokens
        déclarés. Un lot est tout ou rien côté API : une seule clé suffit pour tout le lot.
        """
        key = uuid.uuid4().hex
        for entry in entries:
            entry["extra"] = {**(entry.get("extra") or {}), "cle_envoi": key}
        cycle = entries[0].get("cycle")
        for attempt in range(self._eq.max_retries + 1):
            try:
                if len(entries) == 1:
                    self._eq.post("/logs", entries[0])
                else:
                    self._eq.post_batch("/logs", entries)
                return
            except ApiUnavailableError as exc:
                if self._logs_recorded(key, cycle):
                    return
                if attempt == self._eq.max_retries:
                    log.warning("%d log(s) non envoyé(s) : %s", len(entries), exc)
                    return
                log.warning("envoi de logs incertain, relecture avant nouvel essai : %s", exc)
                self._eq.backoff(attempt)
            except (ApiRequestError, ApiResponseError) as exc:
                log.warning("%d log(s) refusé(s) par l'app de l'équipe : %s", len(entries), exc)
                return

    def _logs_recorded(self, key: str, cycle: str | None) -> bool:
        """L'envoi portant cette clé est-il déjà en base ? Dans le doute (relecture
        impossible), on répond non : un doublon vaut mieux qu'une trace perdue."""
        try:
            rows = (
                self._eq.all("/logs", cycle=cycle)
                if cycle
                else self._eq.all("/logs", tri="-id", limit=PAGE_SIZE)
            )
        except (ApiRequestError, ApiUnavailableError, ApiResponseError):
            return False
        return any((row.get("extra") or {}).get("cle_envoi") == key for row in rows)

    def create_opportunity(self, opportunity: OpportunityCreate) -> WriteResult:
        payload = m.opportunity_to_prof(OpportunityCreate.model_validate(opportunity.model_dump()))
        result = self._create("/opportunites", opportunity.idempotency_key, payload)
        if result.status == "duplicate":
            return self._update_if_changed(result.id, payload)
        if result.created:
            self._log(
                m.write_log(
                    self._cycle,
                    "ecriture",
                    f"opportunites/{result.id}",
                    payload["score_justification"],
                    payload["sources"],
                )
            )
        return result

    def _open_question_on(self, subject: str | None) -> int | None:
        """Une question encore ouverte sur le même objet : on n'en ouvre pas une deuxième."""
        if not subject:
            return None
        for row in self._eq.all("/questions", objet=subject):
            if row.get("objet") == subject and row.get("statut") in (None, "ouverte"):
                return int(row["id"])
        return None

    def create_question(self, question: QuestionCreate) -> WriteResult:
        payload = m.question_to_prof(QuestionCreate.model_validate(question.model_dump()))
        existing = self._open_question_on(payload["objet"])
        if existing is not None:
            self._known_keys("/questions")[question.idempotency_key] = existing
            return WriteResult(id=existing, status="duplicate")
        result = self._create("/questions", question.idempotency_key, payload)
        if result.created:
            self._log(
                m.write_log(
                    self._cycle,
                    "question",
                    f"questions/{result.id}",
                    f"Doute : {question.question} En attente d'une réponse humaine : ce qui "
                    f"en dépend est mis de côté, le reste du cycle continue. "
                    f"{question.context}",
                    payload["sources"],
                )
            )
        return result

    def record_run(
        self,
        run_id: str,
        summary: dict[str, Any],
        failed: str | None = None,
        llm_calls: Sequence[LlmCall] = (),
    ) -> None:
        """Fin de cycle : chaque appel au LLM et le résumé, regroupés en lots de 500."""
        entries = [m.llm_call_log(run_id, call) for call in llm_calls]
        entries.append(m.run_log(run_id, summary, failed=failed))
        for start in range(0, len(entries), LOG_BATCH):
            self._send_logs(entries[start : start + LOG_BATCH])

    def tokens_used_since(self, since: datetime) -> int:
        """Tokens consommés depuis ``since``, relus dans les logs ``appel_llm`` de l'app."""
        rows = self._eq.all("/logs", action="appel_llm", since=since.isoformat())
        return sum((r.get("tokens_entree") or 0) + (r.get("tokens_sortie") or 0) for r in rows)

    def record_llm_calls(self, run_id: str, calls: Sequence[LlmCall]) -> None:
        """Appels LLM du cycle, envoyés dès la fin de l'étape (pas seulement en fin de cycle).

        Même envoi sûr que le reste : un lot sans réponse est relu avant d'être renvoyé.
        """
        entries = [m.llm_call_log(run_id, call) for call in calls]
        for start in range(0, len(entries), LOG_BATCH):
            self._send_logs(entries[start : start + LOG_BATCH])

    # ─── Administration : refusée, le référentiel appartient au prof ─

    def create_theme(self, theme: ThemeCreate) -> Theme:
        raise ApiRequestError(405, READ_ONLY)

    def update_theme(self, theme_id: int, changes: ThemeUpdate) -> Theme:
        raise ApiRequestError(405, READ_ONLY)

    def create_entity(self, entity: EntityCreate) -> Entity:
        raise ApiRequestError(405, READ_ONLY)

    def update_entity(self, entity_id: int, changes: EntityUpdate) -> Entity:
        raise ApiRequestError(405, READ_ONLY)
