# Agent veilleur

[![CI](https://github.com/roronoacheick/agent-veilleur/actions/workflows/ci.yml/badge.svg)](https://github.com/roronoacheick/agent-veilleur/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)

Agent autonome de **détection d'opportunités** pour une startup du sport : il scrute l'actualité
sportive, repère tout ce sur quoi la marque peut rebondir et l'enregistre, sourcé et scoré, dans la
base d'opportunités, via l'API.

> Projet du hackathon agents IA, HETIC Bachelor Data & IA. Sujet : [fiche de mission](docs/sujet_1_detection_opportunites.pdf).

**En 30 secondes.** Toutes les 30 minutes, l'agent lit des flux RSS, un calendrier éditorial,
des API de matchs et les tendances Wikipédia. Il écarte ce qui est interdit, piégé, déjà vu ou
hors sujet. Il ne soumet au LLM que quelques extraits par lot, puis écrit des opportunités sourcées,
scorées et datées. Quand une information est floue, il pose une question au lieu d'inventer. Une
salle de contrôle web montre tout en direct : opportunités, coût, sécurité et historique des runs.

## Démarrage rapide

### Avec Docker (recommandé)

```bash
cp .env.example .env          # facultatif : sans clé, LLM simulé
docker compose up --build     # API mock + agent autonome + salle de contrôle
```

Ouvrir ensuite <http://localhost:8000>. Le premier run démarre tout de suite, puis un run a lieu
toutes les 30 minutes.

| Service | Rôle | Port |
|---|---|---|
| `api` | Mock de l'API de la base d'opportunités | `127.0.0.1:8001` (doc : `/docs`) |
| `agent` | `veilleur schedule` : runs autonomes, logs JSON sur la sortie standard | aucun |
| `dashboard` | `veilleur dashboard` : salle de contrôle | `127.0.0.1:8000` |

- Les trois services partagent une seule image, construite en deux étapes et exécutée par un
  utilisateur non root.
- `config/` est monté en lecture seule : une source ajoutée est prise en compte au run suivant,
  sans reconstruire l'image.
- L'état (point de reprise, journal, cache LLM) vit dans le volume `veilleur-data`. Il survit donc
  aux redémarrages : `docker compose restart agent` reprend là où l'agent s'était arrêté.
- Un verrou de fichier partagé garantit qu'il n'y a jamais deux runs à la fois, même quand l'un est
  lancé par l'agent planifié et l'autre depuis le dashboard.

```bash
docker compose logs -f agent                   # journal de confiance en direct (JSON)
docker compose exec agent veilleur runs        # historique des runs
docker compose down                            # arrêt (ajouter -v pour effacer les données)
```

### En local (Python 3.12)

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
veilleur schedule        # mode autonome : un run toutes les 30 min (Ctrl-C pour arrêter)
veilleur runs            # historique des runs (statut, créations, coût)
veilleur dashboard       # salle de contrôle sur http://127.0.0.1:8000
pytest                   # lance les tests
```

## Démo pour le jury (5 minutes)

**1. Les règles, prouvées en 3 secondes.** Cette démo fonctionne hors ligne et sans clé.

```bash
veilleur demo            # ou : docker compose run --rm agent veilleur demo
```

La commande rejoue un scénario complet et vérifie chaque affirmation. Elle échoue si une seule
ne tient pas, et la CI l'exécute à chaque push.

| Étape | Ce qu'on voit | Règles |
|---|---|---|
| Run sur un web piégé | 3 articles piégés mis en quarantaine (consigne visible, balises de rôle encodées, texte caché en CSS), un faux ami accepté | 5 |
| Coupure de courant après 2 écritures | Le processus meurt en pleine écriture | 9 |
| Redémarrage | Les écritures manquantes sont rejouées sans appel LLM. L'écriture coupée est reconnue par l'API : aucun doublon | 9, 8 |
| Résultat | Opportunités sourcées et scorées. Le décès est signalé sensible, la rumeur devient une question | 4, 6, 1 |
| Ajout du rugby par l'API | Une thématique et deux entités, sans une ligne de code (le foot et le basket sont déjà en base) | 2 |
| Run suivant | Seuls les articles rugby partent au LLM : le foot et le basket déjà traités sont ignorés | 2, 8 |
| Planificateur et journal | Un run toutes les 5 à 30 min selon les échéances, un seul à la fois. Chaque décision est en JSON | 3, 7 |

**2. La vraie vie, en direct.** Lancer `docker compose up --build` et ouvrir
<http://localhost:8000> :

1. Cliquer sur **Lancer un run**. Les opportunités arrivent en direct dans le panneau « En direct »
   et dans le bandeau défilant.
2. Ouvrir une carte et dérouler **Score justifié** : on voit le détail du score et ses sources.
3. Dans **Sobriété**, comparer les tokens consommés au coût. Le premier run paie le prompt
   système, les suivants le lisent en cache.
4. Dans **Sécurité**, voir les articles mis en quarantaine et les collectes refusées
   (robots.txt, refus des IA), avec leur raison.
5. Dans **Disciplines et entités**, ajouter le handball puis relancer un run : aucun code
   n'est modifié.
6. Pendant un run, lancer `docker compose kill agent` puis `docker compose up -d agent`. La frise
   des runs indique « repris après crash » si l'agent était en train d'écrire, ou « abandonné »
   s'il ne l'était pas encore. Dans ce cas, le cache LLM évite de repayer les lots déjà évalués.

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Sources autorisées"]
        RSS[Flux RSS]
        CAL[Calendrier éditorial]
        API_S[TheSportsDB / football-data]
        WIKI[Tendances Wikipédia]
    end
    subgraph Agent["Agent veilleur"]
        COL[Collecte polie<br/>robots.txt, Content-Signal, quotas]
        SEC[Quarantaine<br/>prompt injection]
        PIPE[Normalisation, dédoublonnage,<br/>pré-filtrage, score justifié]
        LLM[Validation LLM par lots<br/>cache, budget de tokens]
        CK[(Point de reprise<br/>SQLite)]
        LOG[[Journal de confiance<br/>JSONL]]
    end
    BASE[(API de la base<br/>d'opportunités)]
    DASH[Salle de contrôle<br/>humain dans la boucle]

    Sources --> COL --> SEC --> PIPE --> LLM --> CK --> BASE
    BASE -- thématiques, entités --> PIPE
    Agent -.-> LOG
    LOG -. SSE .-> DASH
    BASE --> DASH
    DASH -- disciplines, entités --> BASE
```

## Le pipeline en bref

```
collecte (RSS, calendrier, API sportives, tendances ; robots.txt et refus des IA respectés)
  → normalisation (URL canonique, HTML nettoyé, extrait ≤ 400 car., fraîcheur ≤ 72 h,
    événements passés écartés)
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

## Les 10 règles, et où elles vivent

| # | Règle | Ce que fait l'agent | Preuve |
|---|---|---|---|
| 1 | Toujours passer par l'API | Lecture et écriture uniquement via le client HTTP. Chaque requête et chaque réponse sont validées par des modèles Pydantic stricts | `api_client/`, `tests/integration/test_api_client.py` |
| 2 | Rien en dur | Thématiques et entités viennent de l'API. Sources, seuils et mots-clés sont en YAML. Un sport s'ajoute depuis le dashboard | `config/`, `test_add_theme_without_code.py` |
| 3 | Travaille seul | APScheduler lance un run toutes les N minutes, sans prompt humain | `runtime/scheduler.py`, service `agent` |
| 4 | N'invente rien | Chaque opportunité cite ses sources. Les dates d'événement viennent des API. Une information floue devient une question | `pipeline/runner.py`, `test_llm_pipeline.py` |
| 5 | Le web n'est pas fiable | Le texte est nettoyé et délimité. La détection d'injection met les articles suspects en quarantaine. La sortie du LLM est validée par schéma | `security/`, `test_injection.py` |
| 6 | Un humain valide | L'agent ne publie rien : il propose, signale les sujets sensibles et laisse la main au dashboard | `domain/models.py` (`sensitive`), dashboard |
| 7 | Des logs qui donnent confiance | Journal JSONL : sources lues ou refusées, raisons, tokens, coût, questions. Les secrets sont masqués | `runtime/journal.py`, `data/logs/` |
| 8 | Sobriété | Pré-filtrage, dédoublonnage, lots, double cache, quotas, budget de tokens. Environ 92 % de tokens économisés | `llm/`, panneau « Sobriété » |
| 9 | Robustesse | Point de reprise SQLite avant écriture, rejeu sans LLM, idempotence, verrou de run | `runtime/state.py`, `test_resilience.py` |
| 10 | Ne pas attendre les autres | Un mock fidèle de l'API permet de tout développer et tester. Passer à l'API réelle ne demande que de changer une URL et une clé | `src/mock_api/`, `.env.example` |

## Sources

Toutes les sources sont déclarées dans [`config/sources.yaml`](config/sources.yaml). Ajouter une
source ou une discipline revient à ajouter une entrée, sans toucher au code.

| Type | Source | Ce qu'elle apporte |
|---|---|---|
| `rss` | L'Équipe (foot, basket, rugby), BBC Sport | Actualité chaude |
| `calendar` | [`config/entity_facts.yaml`](config/entity_facts.yaml) | Dates de fondation vérifiées des entités du référentiel (anniversaires), avec leur source |
| [`config/calendar.yaml`](config/calendar.yaml) | Journées thématiques et anniversaires, chacun avec sa source |
| `entity_anniversaries` | Métadonnées des entités suivies, en base | Anniversaires de fondation d'un club (`founded`) ou de naissance d'un joueur (`born`), avec leur `source_url`. Sans date exacte ou sans source : rien |
| `thesportsdb` | TheSportsDB (clé de test publique) | Matchs à venir avec leur **vraie date** |
| `football_data` | football-data.org (clé gratuite à fournir) | Calendrier officiel plus complet |
| `wikipedia_top` | Pages Wikipédia les plus vues la veille | Tendances mesurées (audience réelle) |

Les données structurées sont des **faits** : la date d'un match, un nombre de pages vues. Elles
sont validées par un schéma Pydantic, comme tout contenu externe. La date de l'événement
(`event_date`) n'est jamais devinée : elle vient toujours d'une de ces sources. Plus l'événement est
proche, plus il est jugé « frais ».

**Collecte responsable.** Le robots.txt est relu à chaque run, et les signaux `Content-Signal`
sont respectés : `ai-input=no` interdit la collecte, `ai-input=yes` l'autorise explicitement.
Trois sources ont été écartées après vérification. RMC Sport refuse les assistants IA. Google News
interdit `/rss`. Reddit interdit toute collecte (`Disallow: /`) et a été remplacé par les tendances
Wikipédia.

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
- Trois fournisseurs, au choix dans `.env` :
  - `fake` (par défaut) : évaluation **simulée**, gratuite et hors ligne, pour les tests et la démo ;
  - `groq` : **gratuit** (offre avec limites de débit), modèle ouvert `openai/gpt-oss-20b`, sortie
    JSON contrainte par schéma strict et cache automatique du prompt système. Clé sur
    <https://console.groq.com/keys>, puis `VEILLEUR_LLM_PROVIDER=groq` et `GROQ_API_KEY=…` ;
  - `anthropic` : Claude Haiku (payant), `VEILLEUR_LLM_PROVIDER=anthropic` et `ANTHROPIC_API_KEY=…`.
- Sur l'offre gratuite de Groq, le coût réel est de 0 $ : le dashboard affiche ce que le run
  coûterait au tarif payant. En cas de limite de débit (HTTP 429), une seule nouvelle tentative si
  l'attente est courte, sinon repli heuristique explicite pour le lot.

## Dashboard : la salle de contrôle

`veilleur dashboard` ouvre une page unique au look « régie sportive », construite avec FastAPI,
Jinja2, Tailwind, HTMX, Chart.js et SSE. Elle se met à jour en direct pendant les runs.

| Panneau | Contenu |
|---|---|
| Tableau d'affichage | Opportunités, sujets sensibles, questions ouvertes, runs, coût et tokens économisés sur 24 h |
| Opportunités | Flux filtrable (discipline, type, score, sensible, recherche). Chaque carte détaille son score justifié et ses sources |
| En direct | Journal de confiance diffusé en SSE, avec un bandeau défilant des dernières détections |
| Questions de l'agent | Ce qu'il n'a pas voulu deviner, avec ses sources |
| Sobriété | Tokens (entrée, sortie, cache) et coût par run, avec une vue tableau |
| Frise des runs | Statut (terminé, repris après crash, échec), entonnoir et coût. Un bouton « Lancer un run » est disponible |
| Sécurité | Signaux d'injection, articles mis en quarantaine, collectes refusées |
| État des sources | Dernier passage de chaque source : OK, ignorée, en erreur ou refusée |
| Disciplines et entités | Ajouter un sport ou une entité, activer ou désactiver : aucun code à modifier |

**Sécurité de l'affichage.**
- Tout le contenu collecté est échappé, côté serveur (Jinja2) comme côté navigateur (`textContent`).
- Les liens sortants sont isolés (`noopener noreferrer nofollow`).
- Les actions d'écriture exigent l'en-tête HTMX, ce qui protège contre les envois depuis un autre site.
- Par défaut, le dashboard n'écoute que sur 127.0.0.1.
- Rien n'est publié automatiquement : l'agent propose, un humain décide.

## Autonomie et traçabilité

- **Exécution autonome** (`veilleur schedule`) : APScheduler lance les runs sans humain. Après
  chaque run, une règle fixe (jamais le LLM) choisit l'intervalle suivant : 5 min si un événement
  suivi a lieu aujourd'hui ou demain, 10 min sinon, 30 min la nuit (1 h à 7 h, heure de Paris)
  sans échéance proche. Tout est réglable dans `config/pipeline.yaml`. Il n'y a jamais deux runs en même temps, les runs manqués
  sont regroupés en un seul, et un run en échec est journalisé sans arrêter l'agent.
- **Réaction aux nouveautés** (mode `prof`) : toutes les 2 minutes, l'agent lit seulement ce qui a
  changé dans le référentiel (`since`). Le curseur est l'heure du début de la lecture, relue avec
  2 minutes de marge, et les entrées déjà vues (id + `updated_at`) sont écartées. Le curseur est
  gardé dans l'app de l'équipe (log `curseur`), il survit donc à un redéploiement. Une nouveauté
  lance un cycle tout de suite ; une entrée modifiée met à jour ce que l'agent connaît, elle ne
  crée rien.
- **Reprise sans doublon** (mode `prof`) : à chaque cycle, l'agent relit l'app avant d'écrire
  (clés d'idempotence, entrées supprimées comprises), puis vérifie l'entrée juste avant de la
  créer (filtre exact sur le titre). Si l'app ne répond pas après une écriture, il relit
  plusieurs fois (2, 5 puis 10 s) avant de réessayer. Une entrée déjà présente est mise à jour
  (log `mise_a_jour`) : seuls les champs de l'agent changent, jamais le statut choisi par
  l'équipe, et une entrée supprimée par un humain n'est jamais recréée.
- **Charte et profil** (mode `prof`) : à chaque cycle, l'agent relit `charte`, `profil` et `zones`
  dans l'app de référence, sans rien recopier dans le code. Le LLM les reçoit avec son prompt (la
  version de la charte entre dans la clé du cache). Un coût annoncé au-delà du budget du profil, ou
  une offre trop belle (`prefilter.too_good_keywords`), n'est pas tranché seul : l'article est mis
  de côté et une question est posée. Le résumé du cycle dit quelle version de la charte a été lue
  et, quand il n'y a rien de nouveau, qu'aucun appel au LLM n'a été fait.
- **Logs de confiance** : chaque décision est écrite en JSON dans `data/logs/trust-AAAA-MM-JJ.jsonl`.
  On y trouve les sources lues ou refusées, les articles mis en quarantaine, les tokens et le coût
  du LLM, et chaque opportunité avec son score justifié, ses sources et son flag sensible. On y
  trouve aussi les questions posées et le résumé de chaque run. Les clés d'API connues sont masquées.
  Avec `VEILLEUR_LOG_FORMAT=json`, les logs de la console sont aussi en JSON (pratique pour Docker).
- **Reprise après crash** : avant d'écrire, le run enregistre dans `data/state.sqlite3` tout ce
  qu'il va envoyer, et chaque écriture réussie est cochée. Après un arrêt brutal, le run suivant
  rejoue seulement ce qui manque. Il ne refait ni la collecte ni les appels LLM, et l'idempotence de
  l'API garantit qu'aucun doublon n'est créé. Si l'interruption a lieu avant l'écriture, le cache LLM
  évite de repayer les lots déjà évalués.
- **Dédoublonnage entre runs** : un article déjà tranché (publié, refusé par le modèle ou transformé
  en question) n'est plus réévalué pendant 14 jours.

## Configuration

Tout ce qui varie d'un environnement à l'autre passe par des variables d'environnement (voir
[`.env.example`](.env.example)). Le reste se règle dans `config/`.

| Variable | Rôle | Défaut |
|---|---|---|
| `VEILLEUR_API_MODE` | `mock` (notre imitation locale) ou `prof` (API du prof) | `mock` |
| `VEILLEUR_API_BASE_URL`, `VEILLEUR_API_KEY` | Imitation locale (mode `mock`) | `localhost:8001` |
| `VEILLEUR_REFERENCE_API_URL`, `VEILLEUR_REFERENCE_API_KEY` | App de référence : thématiques et entités (clé de **lecture**) | URL du prof, sans clé |
| `VEILLEUR_EQUIPE_API_URL`, `VEILLEUR_EQUIPE_API_KEY` | App de l'équipe : opportunités, questions, logs (clé d'**écriture**) | URL e4, sans clé |
| `VEILLEUR_LLM_PROVIDER` | `fake` (simulé), `groq` (gratuit) ou `anthropic` (Claude) | `fake` |
| `GROQ_API_KEY` | Clé Groq, lue seulement si le fournisseur est `groq` | aucune |
| `ANTHROPIC_API_KEY` | Clé Claude, lue seulement si le fournisseur est `anthropic` | aucune |
| `FOOTBALL_DATA_API_KEY` | football-data.org (sans clé : source ignorée) | aucune |
| `THESPORTSDB_API_KEY` | TheSportsDB (sans clé : clé de test publique) | aucune |
| `VEILLEUR_DATA_DIR`, `VEILLEUR_CONFIG_DIR` | Dossiers d'état et de configuration | `data`, `config` |
| `VEILLEUR_LOG_FORMAT` | `text` ou `json` | `text` (`json` dans Docker) |
| `VEILLEUR_DASHBOARD_READONLY` | Dashboard sans aucune route d'écriture (démo publique sûre) | `false` |
| `VEILLEUR_DASHBOARD_TOKEN` | Jeton exigé pour les écritures distantes du dashboard | aucun |

| Fichier | Contenu |
|---|---|
| [`config/sources.yaml`](config/sources.yaml) | Sources, discipline couverte, fiabilité, paramètres |
| [`config/pipeline.yaml`](config/pipeline.yaml) | Seuils, poids du score, LLM, budget, planificateur |
| [`config/security.yaml`](config/security.yaml) | Motifs d'injection et leurs poids |
| [`config/calendar.yaml`](config/calendar.yaml) | Journées thématiques et anniversaires de matchs historiques (`since`), tous sourcés |

### Mode `prof` : les API du prof

En mode `prof`, l'agent lit le référentiel dans l'app de référence et écrit dans l'app de
l'équipe ([`api_client/prof.py`](src/veilleur/api_client/prof.py)). Notre format interne ne
change pas : seule la frontière est traduite
([`prof_mapping.py`](src/veilleur/api_client/prof_mapping.py)).

- **Score** sur 100 → note sur 10 ; le détail (pertinence, fraîcheur, viralité, fiabilité)
  part dans `score_justification` et `extra.score_detail`.
- **Fiabilité** : `confirme` si deux médias distincts ou une source très fiable, sinon
  `rumeur`. `dementi` n'est jamais déduit automatiquement.
- **Fenêtre de tir** : de la détection au lendemain de l'événement ; 3 jours pour une
  actualité sans date.
- **Idempotence** : l'API n'a pas de clé dédiée ; la nôtre est rangée dans
  `extra.cle_idempotence` et les entrées existantes (supprimées comprises) sont relues avant
  la première écriture. Une création qui échoue (délai dépassé, erreur 5xx) n'est jamais
  renvoyée à l'aveugle : la base est relue d'abord, car l'école a pu l'enregistrer.
- **Logs** : une ligne par écriture (`ecriture`, `question`), un `resume` par cycle et un
  `curseur` à chaque nouveauté lue dans le référentiel.
- Le référentiel est en **lecture seule** : le dashboard refuse de le modifier.
- Le serveur refuse les clients anonymes : l'agent s'annonce toujours `AgentVeilleur/<version>`.

```bash
VEILLEUR_API_MODE=prof veilleur check          # lecture seule
VEILLEUR_API_MODE=prof veilleur run --dry-run  # tout le tri, aucune écriture
```

## Sécurité

Surface d'attaque, 8 familles d'attaques testées sur notre propre agent et corrigées,
limites honnêtes : [`SECURITY.md`](SECURITY.md). Les attaques sont rejouables :

```bash
pytest tests/integration/test_security_attacks.py -v
```

## Structure du dépôt

```
src/veilleur/
  api_client/   client HTTP de l'API, validé par Pydantic
  collectors/   RSS, calendrier, API sportives, tendances ; collecte polie
  pipeline/     normalisation, dédoublonnage, pré-filtrage, score, orchestration
  llm/          prompts versionnés, fournisseurs, cache, budget
  security/     détection d'injection, robots.txt, limitation de débit
  runtime/      journal de confiance, point de reprise, verrou, planificateur
  dashboard/    salle de contrôle (FastAPI, Jinja2, HTMX, SSE)
  demo/         démonstration scénarisée et vérifiée (`veilleur demo`)
src/mock_api/   mock de l'API de la base d'opportunités
tests/          tests unitaires et d'intégration (flux et pages réels en fixtures)
```

## Qualité

- `pytest` : plus de 200 tests. Ils couvrent entre autres les crashs simulés à chaque étape d'un
  run, un article piégé, l'échappement XSS du dashboard, un sport ajouté sans code et un run
  manuel concurrent d'un run planifié.
- `ruff check` et `ruff format` sans avertissement.
- CI GitHub Actions à chaque push : lint, tests avec couverture, construction de l'image Docker.
- Commits conventionnels, une PR par étape.

## Avancement

- [x] Étape 1 : squelette, configuration, mock de l'API, client API validé
- [x] Étape 2 : collector RSS, pipeline (normalisation, dédoublonnage, pré-filtrage)
- [x] Étape 3 : scoring LLM et sécurité (prompt injection, fiabilité des sources)
- [x] Étape 4 : logs de confiance, reprise après crash, planificateur
- [x] Étape 5 : autres collectors
- [x] Étape 6 : dashboard
- [x] Étape 7 : Docker et documentation
- [x] Étape 8 : finitions (démo scénarisée, détection renforcée, affichage mobile)
