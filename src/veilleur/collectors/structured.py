"""Socle des collectors de données structurées (API JSON, fichiers de calendrier).

Ces sources fournissent des FAITS (date d'un match, rang d'audience) : ils sont
validés par un schéma Pydantic avant d'entrer dans le pipeline, comme tout
contenu externe. Une réponse qui ne respecte pas le schéma est rejetée, jamais
« devinée ».
"""

from __future__ import annotations

import json
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from veilleur.collectors.base import Collector, CollectResult
from veilleur.collectors.http import FetchDeniedError, FetchError, PoliteFetcher
from veilleur.config.sources import SourceConfig

P = TypeVar("P", bound=BaseModel)


class Params(BaseModel):
    """Base des réglages ``params`` d'une source : clés inconnues refusées."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ApiPayload(BaseModel):
    """Base des réponses d'API : champs inconnus ignorés, champs utiles validés."""

    model_config = ConfigDict(extra="ignore", frozen=True)


def load_params[P: BaseModel](
    model: type[P], source: SourceConfig, result: CollectResult
) -> P | None:
    try:
        return model.model_validate(source.params)
    except ValidationError as exc:
        first = exc.errors()[0]
        result.errors.append(
            f"source {source.id} : params invalides ({first['loc']}: {first['msg']})"
        )
        return None


class JsonApiCollector(Collector):
    def __init__(self, fetcher: PoliteFetcher) -> None:
        self._fetcher = fetcher

    @staticmethod
    def must_stop(result: CollectResult) -> bool:
        """Refus robots.txt ou quota atteint : inutile d'interroger davantage ce domaine."""
        return bool(result.denied) or result.skipped is not None

    def get_json(
        self,
        url: str,
        source: SourceConfig,
        result: CollectResult,
        *,
        headers: dict[str, str] | None = None,
        display_url: str | None = None,
    ) -> Any | None:
        """GET + décodage JSON ; refus et erreurs consignés, jamais levés.

        ``display_url`` remplace l'URL dans les messages quand elle contient une clé.
        """
        shown = display_url or url
        try:
            fetched = self._fetcher.get(url, per_minute=source.rate_limit_per_min, headers=headers)
        except FetchDeniedError as exc:
            result.denied.append((shown, exc.reason))
            return None
        except FetchError as exc:
            if exc.status == 429:  # quota de l'API atteint : on n'insiste pas
                result.skipped = "quota de requêtes de l'API atteint : reprise au prochain run"
            else:
                result.errors.append(str(exc).replace(url, shown))
            return None
        finally:
            result.requests += 1
        if fetched.not_modified:
            result.not_modified += 1
            return None
        try:
            return json.loads(fetched.content)
        except ValueError:
            result.errors.append(f"réponse JSON illisible : {shown}")
            return None
