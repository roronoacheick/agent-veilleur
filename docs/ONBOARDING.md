# Intégration de l'équipe — agent veilleur (pour Lucie)

Bienvenue 👋 Ce guide te met au même niveau que Cheickna et Nour : récupérer le projet,
le faire tourner en local, comprendre où on en est, et contribuer proprement. Compte ~30 min.

> **Les clés sont des secrets.** Cheickna te les donnera **en privé**. Elles vont uniquement
> dans ton fichier `.env`, jamais dans Git, une capture d'écran ou un message public. Pour
> juste développer et lancer les tests, tu n'as **besoin d'aucune clé** (mode imitation local).

---

## 1. Ce qu'est le projet

Un agent de veille pour une startup du sport : il lit l'actualité (RSS, API sportives…),
**trie** avec un LLM ce qui mérite une prise de parole, et **écrit** des opportunités dans une
base. Sujet 1 du hackathon, « Détection d'opportunités ».

Ce qui est déjà fait :
- collecte responsable (robots.txt, anti-injection), tri heuristique + **LLM Groq (gratuit)** ;
- **deux modes** : `mock` (imitation locale, pour dev/tests) et `prof` (vraies API de l'école) ;
- **dashboard** web (opportunités, coûts, sécurité, runs) ;
- football + **basket**, anniversaires sourcés, **prompt v2** (questions seulement pour un vrai doute) ;
- **sécurité durcie** : voir [`SECURITY.md`](../SECURITY.md) (8 familles d'attaques testées) ;
- déployé par Nour sur le portail du prof (voir [`DEPLOIEMENT.md`](DEPLOIEMENT.md)).

Stack : Python 3.12, FastAPI, Docker. Tout est testé (≈ 298 tests) et tourne hors ligne en mode mock.

---

## 2. Installer le projet (sans aucune clé)

Il te faut **Python 3.12** et **Git**. (Docker est optionnel, utile seulement pour tout lancer
comme en prod.)

```bash
git clone https://github.com/roronoacheick/agent-veilleur.git
cd agent-veilleur
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Le `.env` par défaut est en mode `mock` : rien ne sort de ta machine.

---

## 3. Vérifier que tout marche

```bash
pytest                 # ≈ 298 tests, tout doit passer
veilleur demo          # démonstration scénarisée (14/14), sans clé ni réseau
```

Si les deux passent, ton environnement est bon. 🎉

Pour voir l'agent tourner en local (toujours en mode imitation) :

```bash
veilleur-mock          # terminal 1 : imitation de l'API sur http://localhost:8001
```
```bash
veilleur run --dry-run # terminal 2 : un run complet, sans rien écrire
veilleur dashboard     # puis ouvre http://127.0.0.1:8000
```

---

## 4. Comprendre le code (les endroits qui comptent)

| Où | Quoi |
|---|---|
| `src/veilleur/pipeline/runner.py` | le cœur : collecte → tri → écriture |
| `src/veilleur/collectors/` | les sources (RSS, API sportives, calendrier, anniversaires) |
| `src/veilleur/llm/` | le LLM : fournisseurs (Groq), prompts (`prompts/score_v2.md`), schéma |
| `src/veilleur/security/` | anti-injection, robots.txt, anti-SSRF |
| `src/veilleur/api_client/` | `client.py` (imitation) et `prof.py` (API du prof) |
| `src/veilleur/dashboard/` | la salle de contrôle web |
| `config/` | sources, seuils, sécurité, calendrier (modifiables sans toucher au code) |
| `SECURITY.md` | le rapport de sécurité (mission de mercredi) |

Lis le `README.md` : il explique l'architecture et les 10 règles du projet.

---

## 5. La règle d'or : comment on contribue

**On ne pousse JAMAIS directement sur `main`.** On travaille sur une branche, puis on ouvre une
**pull request (PR)** qui est fusionnée. **On garde les branches** après fusion (elles servent
d'historique). Pas de trace d'IA dans les commits ou les PR.

```bash
git switch main && git pull           # repartir du dernier main
git switch -c feat/ma-fonctionnalite  # une branche par sujet
# ... tes modifications ...
pytest && ruff check . && ruff format --check .   # tout doit passer avant de pousser
git add -A && git commit -m "feat: ..."
git push -u origin feat/ma-fonctionnalite
gh pr create                          # ouvre la PR (ou via le site GitHub)
```

Avant de demander une fusion : **tests verts, lint propre**. La CI le revérifie à chaque push.

---

## 6. Si tu dois lancer contre les vraies API du prof (optionnel)

Seulement si tu en as besoin (sinon reste en mode mock). Demande les clés à Cheickna **en
privé**, puis dans ton `.env` :

```
VEILLEUR_API_MODE=prof
VEILLEUR_REFERENCE_API_KEY=<clé de lecture hk_532233…>
VEILLEUR_EQUIPE_API_KEY=<clé d'écriture hk_a55c80…>
VEILLEUR_LLM_PROVIDER=groq
GROQ_API_KEY=<clé gsk_…>
```

⚠️ En mode `prof`, `veilleur run` **écrit en vraie production** (la base e4 que le prof évalue).
Pour juste tester sans écrire : `veilleur run --dry-run`. Et préviens l'équipe avant, pour
qu'on ne soit pas plusieurs à écrire en même temps.

---

## 7. Où on en est (décembre, hackathon)

- Niveaux 1 et 2 en cours. Mercredi = **Security** (notre `SECURITY.md` est fait), **Effective
  Finance** (sobriété/coût) et **Night Shift Trust** (autonomie/reprise).
- Prochaine mission : **« Hack My Agent »** (attaquer les autres équipes, dans le cadre autorisé).
- Demande à Cheickna/Nour de t'ajouter à **l'équipe sur le site** (les missions sont notées en
  équipe, un seul dépôt pour tout le monde).

---

## 8. Prompt à donner à ton Claude

Ouvre Claude Code dans le dossier du projet et colle ceci :

```text
Je rejoins une équipe sur le projet « agent veilleur » (hackathon HETIC, sujet 1, détection
d'opportunités). Le dépôt est github.com/roronoacheick/agent-veilleur, branche main. Le guide
d'intégration est dans docs/ONBOARDING.md : lis-le d'abord, puis aide-moi à installer le projet
en local (Python 3.12, venv, pip install -e ".[dev]", cp .env.example .env), à lancer pytest et
veilleur demo, et explique-moi l'architecture (README.md) et ce qui est déjà fait.

Règles à respecter :
- On ne pousse jamais sur main : branche feat/… + pull request, et on garde les branches.
  Pas de trace d'IA dans les commits/PR (ni Co-Authored-By ni mentions générées).
- Les clés sont des secrets : je les tape moi-même dans .env, jamais dans Git. Pour développer,
  le mode mock par défaut ne demande aucune clé ; ne me demande pas de clés.
- Avant toute PR : pytest + ruff check . + ruff format --check . doivent passer.
- Si je passe un jour en mode prof, `veilleur run` écrit en vraie production : préférer
  `veilleur run --dry-run` et prévenir l'équipe.

Commence par vérifier que j'ai Python 3.12 et Git, puis guide-moi pas à pas pour l'installation.
```

Des questions ? Demande à Cheickna ou Nour. Bon code 🚀
```
