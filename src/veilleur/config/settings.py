"""Paramètres d'exécution lus depuis l'environnement (préfixe ``VEILLEUR_``) ou ``.env``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    """Tout ce qui varie d'un environnement à l'autre. Aucune valeur métier ici :
    thématiques et entités viennent de l'API, les sources de ``config/sources.yaml``."""

    model_config = SettingsConfigDict(
        env_prefix="VEILLEUR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # API de la base d'opportunités (mock ou API pédagogique : seule l'URL change)
    api_base_url: str = "http://localhost:8001"
    api_key: SecretStr = SecretStr("dev-key-change-me")
    api_timeout_s: float = Field(default=10.0, gt=0, le=120)
    api_max_retries: int = Field(default=3, ge=0, le=10)

    # Dashboard : en lecture seule, aucune route d'écriture n'est exposée (démo publique sûre).
    # Un jeton rend les écritures accessibles à distance sans passer en lecture seule.
    dashboard_readonly: bool = False
    dashboard_token: SecretStr | None = None

    # Quelle base l'agent utilise :
    # - ``mock`` : notre imitation locale (api_base_url / api_key), pour les tests et la démo ;
    # - ``prof`` : les API du prof. Le référentiel (thématiques, entités) se lit dans l'app de
    #   référence (clé de lecture) ; opportunités, questions et logs s'écrivent dans l'app de
    #   l'équipe (clé d'écriture).
    api_mode: Literal["mock", "prof"] = "mock"
    reference_api_url: str = "https://reference.dia3.certif.academy/api/v1"
    reference_api_key: SecretStr | None = None
    equipe_api_url: str = "https://e4.dia3.certif.academy/api/v1"
    equipe_api_key: SecretStr | None = None

    # Fichiers locaux
    config_dir: Path = Path("config")
    data_dir: Path = Path("data")

    # Comportement
    log_level: LogLevel = "INFO"
    log_format: Literal["text", "json"] = "text"
    user_agent: str = Field(
        default="AgentVeilleur/0.1 (+https://github.com/roronoacheick/agent-veilleur)",
        min_length=10,
    )
    llm_provider: str = Field(default="fake", pattern=r"^(fake|anthropic|groq)$")
    llm_model: str | None = None  # surcharge du modèle défini dans pipeline.yaml

    # Clés des fournisseurs LLM (noms usuels, sans préfixe), lues aussi depuis .env.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")

    # Clés des API sportives (noms usuels, sans préfixe). Absentes : source ignorée
    # (football-data) ou clé de test publique (TheSportsDB).
    football_data_api_key: SecretStr | None = Field(
        default=None, validation_alias="FOOTBALL_DATA_API_KEY"
    )
    thesportsdb_api_key: SecretStr | None = Field(
        default=None, validation_alias="THESPORTSDB_API_KEY"
    )

    def secret_values(self) -> list[str]:
        """Valeurs à masquer dans les journaux."""
        keys = [
            self.api_key,
            self.dashboard_token,
            self.reference_api_key,
            self.equipe_api_key,
            self.football_data_api_key,
            self.thesportsdb_api_key,
            self.anthropic_api_key,
            self.groq_api_key,
        ]
        return [k.get_secret_value() for k in keys if k is not None]

    @field_validator("api_base_url", "reference_api_url", "equipe_api_url")
    @classmethod
    def _valid_url(cls, value: str) -> str:
        HttpUrl(value)  # lève une ValidationError si l'URL est invalide
        return value.rstrip("/")

    @property
    def llm_api_key(self) -> str | None:
        """Clé du fournisseur LLM choisi (None pour « fake »)."""
        key = {"anthropic": self.anthropic_api_key, "groq": self.groq_api_key}.get(
            self.llm_provider
        )
        return key.get_secret_value() if key else None

    @property
    def entity_facts_file(self) -> Path:
        return self.config_dir / "entity_facts.yaml"

    @property
    def sources_file(self) -> Path:
        return self.config_dir / "sources.yaml"

    @property
    def pipeline_file(self) -> Path:
        return self.config_dir / "pipeline.yaml"

    @property
    def security_file(self) -> Path:
        return self.config_dir / "security.yaml"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.sqlite3"

    @property
    def run_lock_file(self) -> Path:
        return self.data_dir / "run.lock"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
