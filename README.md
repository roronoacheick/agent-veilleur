# Agent veilleur

[![CI](https://github.com/roronoacheick/agent-veilleur/actions/workflows/ci.yml/badge.svg)](https://github.com/roronoacheick/agent-veilleur/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)

Agent autonome de **détection d'opportunités** pour une startup du sport : il scrute l'actualité
sportive, repère tout ce sur quoi la marque peut rebondir et l'enregistre, sourcé et scoré, dans la
base d'opportunités, via l'API.

> Projet du hackathon agents IA, HETIC Bachelor Data & IA. Sujet : [fiche de mission](docs/sujet_1_detection_opportunites.pdf).

🚧 **En construction.** La documentation complète (architecture, règles, sécurité, coûts) arrive au
fil des étapes.

## Démarrage rapide

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" && cp .env.example .env
veilleur-mock            # mock de l'API sur http://localhost:8001 (doc : /docs)
```

Dans un second terminal :

```bash
veilleur check           # vérifie la config et la connexion à l'API
pytest                   # lance les tests
```

## Avancement

- [x] Étape 1 : squelette, configuration, mock de l'API, client API validé
- [ ] Étape 2 : collector RSS, pipeline (normalisation, dédoublonnage, pré-filtrage)
- [ ] Étape 3 : scoring LLM et sécurité (prompt injection, fiabilité des sources)
- [ ] Étape 4 : logs de confiance, reprise après crash, planificateur
- [ ] Étape 5 : autres collectors
- [ ] Étape 6 : dashboard
- [ ] Étape 7 : Docker et documentation
- [ ] Étape 8 : finitions
