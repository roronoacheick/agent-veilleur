"""Point d'entrée : ``python -m mock_api`` ou ``veilleur-mock``."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "mock_api.app:create_app",
        factory=True,
        host=os.getenv("MOCK_API_HOST", "127.0.0.1"),
        port=int(os.getenv("MOCK_API_PORT", "8001")),
    )


if __name__ == "__main__":
    main()
