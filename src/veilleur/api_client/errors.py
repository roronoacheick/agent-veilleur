"""Erreurs du client API."""

from __future__ import annotations


class ApiError(Exception):
    """Erreur générique du client API."""


class ApiUnavailableError(ApiError):
    """API injoignable ou en erreur serveur après toutes les tentatives."""


class ApiRequestError(ApiError):
    """Requête refusée par l'API (4xx) : format ou droits à corriger, pas de nouvel essai."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HTTP {status_code} : {detail}")
        self.status_code = status_code
        self.detail = detail


class ApiResponseError(ApiError):
    """Réponse de l'API dans un format inattendu."""
