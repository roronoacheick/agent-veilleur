"""Accès à la base d'opportunités, exclusivement via l'API."""

from veilleur.api_client.client import ApiClient, WriteResult
from veilleur.api_client.errors import (
    ApiError,
    ApiRequestError,
    ApiResponseError,
    ApiUnavailableError,
)

__all__ = [
    "ApiClient",
    "ApiError",
    "ApiRequestError",
    "ApiResponseError",
    "ApiUnavailableError",
    "WriteResult",
]
