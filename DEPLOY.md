# Déployer l'agent veilleur

Ce guide permet de remettre l'agent en route sans connaître l'équipe. Il ne contient aucun
secret : les clés se demandent à l'équipe pédagogique et vont dans `.env`, jamais dans le dépôt.

L'agent lit l'actualité sportive (RSS, API), évalue les candidats avec un LLM et écrit des
opportunités de prise de parole dans l'app de l'équipe (`e4`). Il tourne seul, en conteneur,
et se déclenche lui-même toutes les 5 à 30 minutes.

## 1. Prérequis

| Élément | Version ou détail |
|---|---|
| Python | 3.12 ou plus (pour lancer en local et les tests) |
| Docker | Docker Desktop ou Docker Engine avec `docker compose` v2 et `buildx` |
| Git | pour cloner le dépôt |
| Compte Docker Hub | pour publier l'image lue par le portail |
| Portail de déploiement | https://deploy-dia3.edrun.dev, un conteneur par équipe |
| Clés de l'API du prof | une clé de **lecture** (app de référence), une clé d'**écriture** (app de l'équipe) |
| Clé LLM | Groq (offre gratuite, https://console.groq.com/keys) ou Anthropic |
| Optionnel | clé football-data.org ; sans elle, la source est ignorée |

## 2. Variables d'environnement

Copiez `.env.example` en `.env`. Le fichier `.env` est ignoré par git et exclu de l'image
Docker (`.dockerignore`). Sur le portail, les mêmes variables se saisissent dans l'interface.

| Variable | Rôle | Valeur en production |
|---|---|---|
| `VEILLEUR_API_MODE` | `mock` = simulateur local, `prof` = vraies API | `prof` |
| `VEILLEUR_REFERENCE_API_URL` | app de référence (lecture : charte, thématiques, entités) | `https://reference.dia3.certif.academy/api/v1` |
| `VEILLEUR_REFERENCE_API_KEY` | clé de **lecture**, secrète | à demander |
| `VEILLEUR_EQUIPE_API_URL` | app de l'équipe (écriture : opportunités, questions, logs) | `https://e4.dia3.certif.academy/api/v1` |
| `VEILLEUR_EQUIPE_API_KEY` | clé d'**écriture**, secrète | à demander |
| `VEILLEUR_API_TIMEOUT_S` | délai maximal par appel, en secondes | `10` |
| `VEILLEUR_API_MAX_RETRIES` | nouvelles tentatives sur erreur réseau ou 5xx | `3` |
| `VEILLEUR_LLM_PROVIDER` | `fake` (hors ligne), `groq` ou `anthropic` | `groq` |
| `VEILLEUR_LLM_MODEL` | surcharge du modèle de `config/pipeline.yaml` (facultatif) | vide |
| `GROQ_API_KEY` / `ANTHROPIC_API_KEY` | clé du LLM choisi, secrète | à créer |
| `FOOTBALL_DATA_API_KEY` | source football-data.org (facultatif), secrète | vide ou clé |
| `THESPORTSDB_API_KEY` | source TheSportsDB ; vide = clé de test publique | vide |
| `VEILLEUR_CONFIG_DIR` | dossier des fichiers de configuration | `/app/config` (image) |
| `VEILLEUR_DATA_DIR` | état, point de reprise, journal local | `/data` (image) |
| `VEILLEUR_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`… | `INFO` |
| `VEILLEUR_LOG_FORMAT` | `text` ou `json` (une ligne JSON par événement) | `json` |
| `VEILLEUR_USER_AGENT` | identité envoyée aux sources | valeur de `.env.example` |
| `VEILLEUR_DASHBOARD_READONLY` | dashboard local sans route d'écriture | `true` si exposé |
| `VEILLEUR_DASHBOARD_TOKEN` | jeton pour écrire depuis le dashboard à distance, secret | vide |
| `VEILLEUR_API_BASE_URL`, `VEILLEUR_API_KEY`, `MOCK_API_*` | simulateur local uniquement | inutiles en `prof` |

Pour vérifier une clé, regardez seulement si elle est présente et son préfixe. Ne l'affichez,
ne la copiez et ne la commitez jamais.

## 3. Installation, commande par commande

```bash
git clone https://github.com/roronoacheick/agent-veilleur.git
cd agent-veilleur
cp .env.example .env              # puis remplir les clés dans .env

# Option A : en local (développement)
python -m venv .venv
source .venv/bin/activate         # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
veilleur demo                     # scénario complet hors ligne, aucune clé
veilleur check                    # configuration et connexion, sans écrire
veilleur run --dry-run            # un cycle complet, sans rien écrire

# Option B : image pour le portail (architecture du serveur : amd64)
docker buildx build --platform linux/amd64 -t <compte>/agent-veilleur:latest --load .
docker run --rm --platform linux/amd64 --env-file .env <compte>/agent-veilleur:latest veilleur run --dry-run
docker push <compte>/agent-veilleur:latest
```

Avant de publier, vérifiez que l'image ne contient aucun `.env` :
`docker run --rm <compte>/agent-veilleur:latest ls -a /app`.

## 4. Lancement et démarrage automatique

- **Sur le portail** : créez le conteneur `agent` avec l'image `<compte>/agent-veilleur:latest`,
  saisissez les variables du §2, puis démarrez. Le portail
  redéploie l'image à chaque `docker push`. N'ouvrez aucun port HTTP.
- **Sur un serveur avec Docker** : `docker compose up -d --build`. Les services ont
  `restart: unless-stopped` : ils redémarrent après un crash ou un redémarrage de la machine.
- La commande de l'image est `veilleur schedule` : l'agent se déclenche lui-même.
  - Un cycle toutes les 5 à 30 minutes, plus souvent à l'approche d'un événement.
  - Une surveillance légère des nouveautés dans l'app entre deux cycles.
  - Réglages dans `config/pipeline.yaml`, section `scheduler`.
- Plafonds de coût : 20 000 tokens par cycle (`run_token_budget`) et 300 000 sur 12 h (`window_token_budget`).
  Au-delà, l'agent passe au score heuristique, sans appel au LLM.

## 5. Après un crash : reprise sans doublon

- Avant d'écrire, chaque cycle enregistre ses écritures prévues dans
  `/data/state.sqlite3` (table `pending_writes`). Le dossier `/data` est un volume conservé.
- Au redémarrage, `resume_interrupted()` rejoue seulement les écritures pas encore faites.
- Chaque entrée porte une clé de dédoublonnage rangée dans `extra`. Avant tout POST, l'agent
  relit l'app (entrées supprimées comprises). Si l'entrée existe déjà, il la met à jour par
  `PATCH` au lieu d'en créer une deuxième.
- Après une écriture incertaine (délai dépassé, 5xx), il relit la base après 2, 5 puis 10 s
  avant tout nouvel essai.
- Testé : conteneur tué en pleine écriture puis relancé. Résultat : 121 puis 125 entrées,
  125 clés distinctes, 0 doublon.

## 6. Où lire les logs

| Où | Contenu |
|---|---|
| App de l'équipe, table `logs` (dashboard ou `GET /logs`) | un `resume` par cycle avec son statut, et chaque `ecriture`, `mise_a_jour`, `question`, `appel_llm` (tokens), `reponse_appliquee` |
| Sortie du conteneur (onglet Logs du portail, `docker compose logs -f agent`) | déroulé des cycles, avertissements, erreurs d'API |
| `/data/logs/trust-*.jsonl` | journal local : un événement par opportunité (clé, statut, score, sources) |
| `veilleur runs` | historique des cycles depuis `state.sqlite3` |

Les clés connues sont masquées avant toute écriture de log.

## 7. Ajouter une thématique ou une source sans modifier le code

- **Thématique ou entité** (club, compétition…) : créez-la et activez-la dans l'app de
  référence. L'agent la relit à chaque cycle : rien à redéployer.
- **Source** : ajoutez une entrée dans `config/sources.yaml` (`id`, `name`, `kind`, `url`,
  `themes`, `reliability`). Les commentaires en tête du fichier décrivent chaque champ.
  - Avec `docker compose`, `./config` est monté dans le conteneur : il suffit de redémarrer.
  - Sur le portail, la configuration est dans l'image : reconstruisez-la et publiez-la (§3),
    sans toucher au code.
  - Le `robots.txt` de chaque source est vérifié à chaque cycle.
- **Charte et budget** : la charte de l'app de référence est relue à chaque cycle.

## 8. Arrêter l'agent

| Besoin | Action |
|---|---|
| Arrêter tout de suite | bouton **Arrêter** du portail, ou `docker compose stop agent` |
| Tester sans écrire | `veilleur run --dry-run` |
| Ne plus écrire dans `e4` | `VEILLEUR_API_MODE=mock`, ou retirer `VEILLEUR_EQUIPE_API_KEY`, puis redémarrer |

Sur `SIGTERM`, le cycle en cours a 30 s pour finir. Rien n'est effacé dans `e4`, et le cycle
coupé reprend au démarrage suivant (§5). Ne lancez jamais `docker compose down -v` sans
accord de l'équipe : cette commande efface le volume `/data`.

## 9. Interfaçage avec les systèmes de production

**Bascule.** `VEILLEUR_API_MODE` choisit le client dans `make_api()`
(`src/veilleur/api_client/__init__.py`) : `ApiClient` (simulateur) ou `ProfApiClient`
(`src/veilleur/api_client/prof.py`). Les deux ont la même interface.

**Droits.**

- La clé de lecture ne sert qu'à l'app de référence. Le client refuse d'y écrire : erreur 405 « lecture seule ».
- La clé d'écriture ne sert qu'aux tables `opportunites`, `questions` et `logs`.
- L'agent ne supprime rien et ne modifie que ses propres champs (`UPDATABLE_FIELDS`). Il ne ressuscite jamais une entrée supprimée par un humain.

**Validation.**

- Chaque entrée est un modèle Pydantic strict (`src/veilleur/domain/models.py`).
- Une entrée invalide est journalisée et mise de côté, sans être envoyée (`Pipeline._write`).
- Elle est revalidée juste avant l'envoi.

**Délais et tentatives** (`_Api` dans `prof.py`) :

- délai de 10 s par appel ;
- 3 nouvelles tentatives espacées de 0,5, 1 puis 2 s sur erreur réseau ou 5xx ;
- 120 requêtes par minute et par clé au plus ;
- sur un 429, attente de la durée `Retry-After` ;
- pas de nouvel essai sur une erreur 4xx.

**Mise en attente.** Les écritures prévues sont conservées dans `state.sqlite3` et renvoyées
au cycle suivant si l'API ne répond plus. Un cycle en échec ne fait jamais planter l'agent.

**Traçabilité.** Chaque écriture laisse un log dans `e4` : heure, action, objet
(`opportunites/<id>`), résultat et cycle. Aucun secret n'est journalisé.

**Désactivation des écritures.** Voir le §8.

## 10. Chaîne CI/CD

- `.github/workflows/ci.yml` s'exécute à chaque push et sur chaque pull request vers `main`.
  - **Qualité** : `ruff check`, `ruff format --check`, `pytest`, puis `veilleur demo`.
  - **Image** : validation de `docker-compose.yml`, construction de l'image, puis vérifications : utilisateur non root `10001` et CLI installée.
  - **Pile complète** : démarrage de la pile (API simulée, agent, dashboard), contrôle de santé, démo dans le conteneur.
- `.github/workflows/backup_e4.yml` : sauvegarde de la base `e4` toutes les 15 min, déposée en artefact GitHub.
- **Mise en production** : une fois la CI verte sur `main`, l'image est construite pour
  `linux/amd64` et publiée sur Docker Hub (§3). Le portail la redéploie automatiquement.
  La publication sur Docker Hub se fait à la main, car la CI n'a pas d'identifiants Docker
  Hub.
- **Avant chaque commit** : `ruff check . && ruff format --check . && pytest -q && veilleur demo`.
