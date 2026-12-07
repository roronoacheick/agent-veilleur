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
veilleur run --dry-run   # un run de veille complet, sans rien écrire
veilleur run             # un run qui alimente la base d'opportunités
pytest                   # lance les tests
```

## Le pipeline en bref

```
collecte (RSS, robots.txt + refus des agents IA respectés)
  → normalisation (URL canonique, HTML nettoyé, extrait ≤ 400 car., fraîcheur ≤ 72 h)
  → dédoublonnage (URL canonique + similarité de titres ; les doublons deviennent des confirmations)
  → quarantaine (détection heuristique de prompt injection, jamais envoyé au LLM)
  → pré-filtrage (seuls les articles citant une entité suivie continuent)
  → classification heuristique, sujets sensibles et score justifié
  → validation LLM par lots (Claude Haiku, extraits seulement, cache, budget de tokens)
  → écriture idempotente via l'API
```

Sur les flux réels, le pré-filtrage écarte environ 70 % des articles avant toute étape coûteuse.
Tous les seuils et mots-clés sont dans [`config/pipeline.yaml`](config/pipeline.yaml), les
sources dans [`config/sources.yaml`](config/sources.yaml).

## Sécurité et LLM

- **Le contenu web est une donnée, jamais une consigne.** Le texte collecté est nettoyé
  (caractères invisibles retirés, balises neutralisées), délimité dans le prompt, et le prompt
  système le rappelle explicitement. La sortie du modèle est un JSON validé par schéma.
- **Détection d'injection** : motifs pondérés dans [`config/security.yaml`](config/security.yaml).
  Un article suspect est mis en quarantaine et journalisé. Testé sur 279 articles réels :
  aucun faux positif.
- **Le LLM ne décide pas seul** : URL, dates, éditeurs et entités viennent toujours des données
  collectées. Le modèle peut ajouter un flag « sensible », jamais en retirer un. Une information
  floue devient une question posée à un humain.
- **Sobriété** : pré-filtrage, lots, cache de prompt et cache des évaluations (SQLite), quota de
  candidats et budget de tokens par run. Sans budget ou en cas d'erreur, repli heuristique
  explicite. Sur les flux réels, environ 92 % de tokens économisés par rapport à un envoi brut.
- Sans clé, le fournisseur simulé (`VEILLEUR_LLM_PROVIDER=fake`) permet de tout faire tourner.
  Pour Claude : `VEILLEUR_LLM_PROVIDER=anthropic` et `ANTHROPIC_API_KEY` dans `.env`.

## Avancement

- [x] Étape 1 : squelette, configuration, mock de l'API, client API validé
- [x] Étape 2 : collector RSS, pipeline (normalisation, dédoublonnage, pré-filtrage)
- [x] Étape 3 : scoring LLM et sécurité (prompt injection, fiabilité des sources)
- [ ] Étape 4 : logs de confiance, reprise après crash, planificateur
- [ ] Étape 5 : autres collectors
- [ ] Étape 6 : dashboard
- [ ] Étape 7 : Docker et documentation
- [ ] Étape 8 : finitions
