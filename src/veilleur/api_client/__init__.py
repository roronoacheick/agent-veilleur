"""Accès à la base d'opportunités, exclusivement via l'API.

Deux implémentations de la même interface :
- ``ApiClient`` : notre imitation locale (tests, démo hors ligne) ;
- ``ProfApiClient`` : les API du prof (référentiel en lecture, écritures dans l'app d'équipe).
"""

from veilleur.api_client.client import ApiClient, WriteResult
from veilleur.api_client.errors import (
    ApiError,
    ApiRequestError,
    ApiResponseError,
    ApiUnavailableError,
)
from veilleur.api_client.prof import ProfApiClient
from veilleur.config.settings import Settings

OpportunityStore = ApiClient | ProfApiClient


def make_api(settings: Settings) -> OpportunityStore:
    """Client choisi par ``VEILLEUR_API_MODE`` (``mock`` par défaut)."""
    if settings.api_mode == "prof":
        return ProfApiClient.from_settings(settings)
    return ApiClient.from_settings(settings)


__all__ = [
    "ApiClient",
    "ApiError",
    "ApiRequestError",
    "ApiResponseError",
    "ApiUnavailableError",
    "OpportunityStore",
    "ProfApiClient",
    "WriteResult",
    "make_api",
]
