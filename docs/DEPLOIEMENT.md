# Déploiement de l'agent veilleur sur le portail du prof

Ce guide explique comment mettre l'agent en production sur le portail de déploiement du
hackathon. Il se lit tel quel. La dernière partie est un prompt à donner à Claude pour être
accompagné pas à pas.

> **Aucune clé dans ce fichier, ni dans Git, ni dans l'image Docker.** Les clés passent en
> privé et vont uniquement dans le `.env` collé sur le portail. C'est la règle du prof : jamais
> dans un dépôt, une capture d'écran ou un message public. Si une clé fuite, il faut la révoquer
> tout de suite et en créer une autre.

---

## 1. Où en est le projet

- **Le code est prêt sur `main`.** Il contient :
  - le branchement sur les API du prof ;
  - le prompt v2 ;
  - le basket ;
  - la démo avec le rugby.
- L'agent a déjà tourné en production depuis le Mac de Cheickna : la base e4 contient
  28 opportunités. **L'agent du Mac est arrêté.** C'est le portail qui prend le relais.
- **Ton travail :**
  1. publier l'image Docker de l'agent sur Docker Hub ;
  2. la lancer sur le portail du prof avec notre `.env`.

### Comment fonctionne le portail du prof

- Adresse : https://deploy-dia3.edrun.dev
- Connexion : `equipe-4`, avec le **mot de passe du dashboard e4**.
- **Un seul conteneur par équipe.** On lui donne :
  - le lien d'une image sur **Docker Hub**, dans un dépôt **public** ;
  - un tag (par exemple `latest`) ;
  - le contenu de notre `.env`.
- **Déploiement continu** : chaque nouvelle image poussée sur Docker Hub est redéployée dans la
  minute.
- Si le conteneur ouvre un port HTTP, il est **public** sur `https://equipe-4-dia3.edrun.dev`.
  **Nous n'en ouvrons pas.** Notre dashboard reste local : publié, son bouton « Lancer un run »
  et son administration seraient accessibles à tout Internet. Pour voir les résultats, on
  utilise le dashboard du prof.

### Ce que fait l'agent, en bref

1. Il **lit** dans l'app de référence du prof (clé de **lecture**) :
   - les thématiques : football et basket actifs ;
   - les entités suivies : il ignore les entités inactives, qui sont des pièges.
2. Il **collecte** l'actualité : flux RSS, football-data, TheSportsDB, calendrier, anniversaires
   vérifiés, tendances Wikipédia.
3. Il **trie** :
   - quarantaine des articles piégés (prompt injection) ;
   - dédoublonnage ;
   - pré-filtre sur les entités suivies ;
   - score heuristique, puis le LLM (Groq, gratuit) sur les 30 meilleurs candidats seulement.
4. Il **écrit** dans l'app de l'équipe e4 (clé d'**écriture**) :
   - les opportunités, au format du prof ;
   - les questions, seulement pour un vrai doute ;
   - les logs : une ligne par écriture et un résumé par cycle.
5. **Pas de doublons**, même si le portail repart de zéro à chaque redéploiement : avant
   d'écrire, l'agent relit la base e4. Chaque entrée porte sa clé dans `extra.cle_idempotence`.

L'image lance d'elle-même l'agent planifié : un run au démarrage, puis un toutes les 30 minutes.
La configuration (`config/`) est incluse dans l'image. Le `.env` en est exclu (`.dockerignore`).

---

## 2. Ce qu'il te faut

| Quoi | Où le trouver |
|---|---|
| Docker Desktop sur ton ordinateur | docker.com |
| Un compte **Docker Hub** et un dépôt **public** `agent-veilleur` | hub.docker.com (gratuit) |
| Le mot de passe du dashboard e4 (pour le portail) | Cheickna, en privé |
| Clé de **lecture** de l'app de référence (commence par `hk_532233`) | Cheickna, en privé |
| Clé d'**écriture** de l'équipe 4 (commence par `hk_a55c80`) | Cheickna, en privé |
| Clé Groq (commence par `gsk_`) | Cheickna, ou ton compte sur console.groq.com |
| Clé football-data, facultative (32 caractères, chiffres et lettres a à f) | Cheickna, ou ton compte sur football-data.org |

⚠️ **Vérifier les préfixes.** La clé `hk_532233…` va sur la ligne **référence**, et la clé
`hk_a55c80…` sur la ligne **équipe**. Les inverser donne une erreur `cle_invalide`.

Dans la suite, remplace `<compte>` par ton identifiant Docker Hub.

---

## 3. Préparer le `.env` (sur ton ordinateur, jamais dans Git)

```bash
git clone https://github.com/roronoacheick/agent-veilleur.git
cd agent-veilleur
git pull                      # être sûr d'avoir le dernier main
```

Crée un fichier `.env.portail` à la racine du projet. Il est ignoré par Git, comme tous les
`.env.*`. Mets-y **exactement** ces lignes, sans guillemets ni espaces autour du `=` :

```
VEILLEUR_API_MODE=prof
VEILLEUR_REFERENCE_API_KEY=<clé de lecture hk_532233…>
VEILLEUR_EQUIPE_API_KEY=<clé d'écriture hk_a55c80…>
VEILLEUR_LLM_PROVIDER=groq
GROQ_API_KEY=<clé gsk_…>
FOOTBALL_DATA_API_KEY=<clé football-data>
```

C'est ce contenu que tu colleras sur le portail. Les adresses des API du prof sont déjà dans le
code.

---

## 4. Construire l'image et la tester **sans rien écrire**

Les serveurs du portail sont très probablement en `linux/amd64`. Un Mac récent est en ARM : il
faut donc **toujours** construire pour `linux/amd64`, sinon le conteneur ne démarre pas.

```bash
docker login                                      # avec ton compte Docker Hub
docker buildx build --platform linux/amd64 -t <compte>/agent-veilleur:latest --load .
```

Vérifie que l'image ne contient aucune clé. La commande doit afficher « aucun .env » :

```bash
docker run --rm --platform linux/amd64 <compte>/agent-veilleur:latest \
  sh -c 'ls -a /app | grep -q "^.env$" && echo "PROBLÈME : .env présent" || echo "aucun .env"'
```

Teste ensuite avec le vrai `.env`. Ces deux commandes **n'écrivent rien** en production :

```bash
docker run --rm --platform linux/amd64 --env-file .env.portail <compte>/agent-veilleur:latest veilleur check
docker run --rm --platform linux/amd64 --env-file .env.portail <compte>/agent-veilleur:latest veilleur run --dry-run
```

Résultat attendu pour `check` :

```
  Référentiel  : https://reference.dia3.certif.academy/api/v1 (lecture)
  Base équipe  : https://e4.dia3.certif.academy/api/v1 (écriture)
  ✓ Basketball     3 entités suivies, …
  ✓ Football       8 entités suivies, …
```

Le `--dry-run` doit afficher une liste d'opportunités et aucune erreur. Compte 2 à 3 minutes.

---

## 5. Publier l'image sur Docker Hub

```bash
docker buildx build --platform linux/amd64 -t <compte>/agent-veilleur:latest --push .
```

Sur hub.docker.com, vérifie que le dépôt `<compte>/agent-veilleur` est bien **public**.

---

## 6. Lancer sur le portail (passage en production)

1. Va sur https://deploy-dia3.edrun.dev et connecte-toi avec `equipe-4` et le mot de passe du
   dashboard e4.
2. **Nouveau conteneur** :
   - image : `<compte>/agent-veilleur` (le lien Docker Hub) ;
   - tag : `latest` ;
   - `.env` : colle le contenu de ton `.env.portail` ;
   - port : **aucun**. L'agent n'a pas besoin d'être joignable, il travaille seul.
3. Lance le déploiement. **Préviens Cheickna** au même moment, pour qu'aucun autre agent ne
   tourne. Le sien est déjà arrêté.

---

## 7. Contrôler que tout va bien

Dans le **portail**, regarde l'état du conteneur, qui doit être en marche, puis ses **logs**. On
attend, en JSON :
- `run_started` ;
- puis des `source_collected` ;
- puis `run_finished` avec `created` (opportunités écrites), `questions` et `errors: 0`.

Dans le **dashboard du prof** (https://e4.dia3.certif.academy/admin), on retrouve :
- les opportunités ;
- les questions, auxquelles un humain répond là ;
- les logs, dont un résumé par cycle du type « Cycle … : 183 articles lus, 13 opportunités
  créées… ».

Le run suivant a lieu 30 minutes plus tard, sans intervention.

---

## 8. Mettre à jour, arrêter, dépanner

**Nouvelle version du code** : après la fusion d'une PR dans `main`, refais l'étape 5 (`git pull`,
puis le `build … --push`). Le portail redéploie dans la minute.

Le portail fournit aussi un webhook et un exemple de workflow GitHub Actions pour automatiser
cette publication. Ce sera une PR à part. Les identifiants Docker Hub iront alors dans les
**secrets** GitHub du dépôt, jamais dans le code.

**Arrêter les écritures** : arrête le conteneur depuis le portail. Rien n'est effacé dans e4.

| Symptôme | Cause probable | Que faire |
|---|---|---|
| Le conteneur ne démarre pas, erreur `exec format error` | image construite pour ARM | reconstruire avec `--platform linux/amd64` et repousser |
| Le portail ne trouve pas l'image | dépôt Docker Hub privé, ou mauvais nom ou tag | rendre le dépôt public ; vérifier `<compte>/agent-veilleur:latest` |
| `403 Forbidden` (page HTML) dans les logs | le serveur du prof refuse les programmes non identifiés, ou l'IP | l'agent s'annonce déjà `AgentVeilleur/<version>` ; si ça persiste, demander au prof |
| `401 cle_invalide` | clé mal copiée, ou lignes référence et équipe inversées | vérifier les préfixes `hk_532233` (référence) et `hk_a55c80` (équipe), sans guillemets |
| Rien n'apparaît dans e4 | `VEILLEUR_API_MODE=prof` absent du `.env` collé | le corriger sur le portail et redéployer |
| Beaucoup de `repli` LLM | quota Groq gratuit atteint (1000 requêtes par jour, 8000 tokens par minute) | normal de temps en temps : le tri heuristique prend le relais |
| TheSportsDB « quota de requêtes atteint » | limite de la clé publique `123` | normal : reprise au run suivant |

---

## 9. Prompt à donner à Claude

Copie ce bloc dans Claude (Claude Code dans le dossier du projet, c'est l'idéal) :

```text
Je dois déployer en production l'agent « veilleur » de mon équipe (hackathon HETIC, sujet 1
« Détection d'opportunités », équipe 4). Le dépôt est github.com/roronoacheick/agent-veilleur,
branche main. Le guide complet est dans docs/DEPLOIEMENT.md : lis-le d'abord, puis
accompagne-moi étape par étape, en français, en m'expliquant simplement chaque commande avant
de la lancer.

Contexte :
- Le déploiement se fait sur le portail du prof (https://deploy-dia3.edrun.dev) : un seul
  conteneur par équipe, lancé depuis une image publique Docker Hub, avec le contenu de notre
  .env collé dans le portail. Chaque nouvelle image poussée est redéployée dans la minute.
- L'image (Dockerfile à la racine) lance par défaut `veilleur schedule` : un run toutes les
  30 min. En production, VEILLEUR_API_MODE=prof : l'agent lit le référentiel dans l'app de
  référence du prof (clé de lecture) et écrit opportunités, questions et logs dans l'app de
  l'équipe e4 (clé d'écriture). Code : src/veilleur/api_client/prof.py.
- L'image doit être construite pour linux/amd64 (docker buildx --platform linux/amd64).
- LLM : Groq (gratuit), prompt src/veilleur/llm/prompts/score_v2.md.

Règles à respecter absolument :
- Les clés sont des secrets : je les tape moi-même dans .env.portail (ignoré par Git) et dans
  le portail. Ne les affiche jamais, ne les écris dans aucun fichier suivi par Git, ne me
  demande pas de te les coller. Pour vérifier une clé, regarde seulement si elle est présente
  et son préfixe (hk_532233 = référence, hk_a55c80 = équipe).
- Vérifie que l'image ne contient aucun .env avant de la pousser sur Docker Hub.
- Avant toute mise en production : `veilleur check` puis `veilleur run --dry-run` dans
  l'image, et tu me montres le résultat.
- N'ouvre aucun port HTTP sur le portail (notre dashboard ne doit pas être public).
- Ne pousse l'image et ne lance le conteneur qu'après mon accord explicite.
- Si un changement de code est nécessaire : une branche feat/…, une PR, pas de push sur main.

Commence par me dire ce dont tu as besoin (Docker Desktop, compte Docker Hub ?) et vérifie
l'étape 2 du guide avec moi.
```
