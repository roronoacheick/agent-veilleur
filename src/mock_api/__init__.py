"""Mock de l'API pédagogique : développer et tester sans dépendre du vrai service."""

from mock_api.app import create_app

__all__ = ["create_app"]
