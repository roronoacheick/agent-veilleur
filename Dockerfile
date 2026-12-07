# syntax=docker/dockerfile:1.7
# Une seule image pour les trois services (API mock, agent autonome, dashboard) :
# seule la commande change. Construction en deux temps pour une image finale
# sans outils de compilation, exécutée par un utilisateur non privilégié.

FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

FROM python:3.12-slim
LABEL org.opencontainers.image.title="agent-veilleur" \
      org.opencontainers.image.description="Détection d'opportunités dans l'actualité sportive" \
      org.opencontainers.image.source="https://github.com/roronoacheick/agent-veilleur" \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VEILLEUR_CONFIG_DIR=/app/config \
    VEILLEUR_DATA_DIR=/data \
    VEILLEUR_LOG_FORMAT=json \
    MOCK_API_DB_PATH=/data/mock_api.sqlite3
RUN useradd --create-home --uid 10001 veilleur \
    && mkdir /data && chown veilleur:veilleur /data
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY config ./config
USER veilleur
VOLUME ["/data"]
CMD ["veilleur", "schedule"]
