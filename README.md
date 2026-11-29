# Leanna — assistante vocale

Leanna est une assistante vocale qui tourne en local sur votre machine et conversationne avec vous de voix à voix, en français. Elle repose sur l'API **Gemini Live** (audio temps réel) et se distingue par trois capacités :

- **Mémoire persistante** : elle retient les faits que vous lui confiez (SQLite) et les retrouve aux sessions suivantes.
- **Missions déléguées** : pour une tâche longue ou en plusieurs étapes, elle confie le travail à un agent autonome qui l'exécute en arrière-plan, puis elle vous annonce le compte rendu dès que la conversation est calme.
- **Capacités qui évoluent** : elle peut faire fabriquer de nouveaux outils Python (par une mission), les faire tester automatiquement, vous demander votre approbation **à voix haute**, puis les réutiliser. Elle peut aussi définir des agents spécialisés réutilisables.

```
Vous  ──micro──▶  Gemini Live (audio ⇄ audio)  ──outils──▶  mémoire, fichiers, missions
                       │                                        │
                       └──◀── annonce des comptes rendus ◀── agents de travail (arrière-plan)
```

## Sommaire

1. [Prérequis](#prérequis)
2. [Installation](#installation)
3. [Utilisation](#utilisation)
4. [Configuration](#configuration)
5. [Architecture](#architecture)
6. [Outils disponibles](#outils-disponibles)
7. [Missions et agents](#missions-et-agents)
8. [Auto-création d'outils (registre)](#auto-création-doutools-registre)
9. [Données et persistance](#données-et-persistance)
10. [Tests](#tests)
11. [Scripts de diagnostic](#scripts-de-diagnostic)
12. [Sécurité et limites connues](#sécurité-et-limites-connues)

## Prérequis

- **Python 3.12 ou plus** (développé et testé sous Windows).
- [**uv**](https://docs.astral.sh/uv/) pour la gestion des dépendances (`uv` gère l'environnement virtuel et le verrouillage via `uv.lock`).
- Une **clé API Gemini** obtenue sur [Google AI Studio](https://aistudio.google.com).
- Un **micro** et des **haut-parleurs** (un casque est recommandé : voir `HALF_DUPLEX` ci-dessous).

## Installation

```bash
# 1. Cloner le dépôt
git clone <url-du-dépôt>
cd leanna-assistant

# 2. Installer les dépendances (google-genai, sounddevice, numpy)
uv sync

# 3. Configurer la clé API
cp .env.example .env
# puis éditez .env et renseignez GEMINI_API_KEY
```

## Utilisation

```bash
uv run python main.py
```

Leanna se connecte à Gemini Live et affiche `Connecté à <modèle>. Parlez !`. Conversez simplement à voix haute :

- vos paroles et ses réponses sont transcrites dans le terminal (`Vous   :` / `Leanna :`) ;
- vous pouvez **l'interrompre** en pleine phrase en commençant à parler (le tampon de lecture est vidé instantanément) ;
- `Ctrl+C` quitte proprement (`Au revoir.`) ;
- en cas d'échec réseau, la session se reconnecte automatiquement en reprenant le contexte (jusqu'à 5 tentatives d'affilée) ;
- si le quota Gemini Live est épuisé, le programme s'arrête avec un message clair plutôt que de réessayer en boucle.

### Exemple de conversation

```
Vous   : Retiens que mon projet Leanna doit être présenté vendredi.
Leanna : C'est noté, je m'en souviendrai.
Vous   : Cherche les trois derniers articles sur les agents vocaux et rédige une synthèse dans un fichier.
Leanna : Je confie ça à un agent, je te tiens au courant. On peut continuer à discuter.
  [agent] étape 1 : recall, write_file
  ...
Leanna : La mission m1 est terminée : la synthèse est dans workspace/synthese.md.
```

## Configuration

Toute la configuration se fait par variables d'environnement (voir `.env.example`) :

| Variable | Défaut | Rôle |
|---|---|---|
| `GEMINI_API_KEY` | — | **Obligatoire.** Clé API Gemini. |
| `GEMINI_LIVE_MODEL` | `gemini-3.1-flash-live-preview` | Modèle Live (voix temps réel) utilisé par Leanna. Vérifiez les modèles disponibles avec `scripts/list_live_models.py`. |
| `GEMINI_WORKER_MODEL` | `gemini-3.8-flash` | Modèle texte des agents de travail (missions déléguées). |
| `HALF_DUPLEX` | non défini | Mettre à `1` **sans casque** : le micro est temporairement ignoré pendant la lecture de Leanna (anti-écho). |
| `LEANNA_ALLOW_PYTHON` | non défini | Mettre à `1` pour activer `run_python` et la création d'outils (`create_tool`). Voir [Sécurité](#sécurité-et-limites-connues). |
| `LEANNA_DB` | `data/leanna.db` | Chemin de la base SQLite (mémoire + missions). |
| `LEANNA_WORKSPACE` | `workspace` | Racine de l'espace de travail fichiers de Leanna. |
| `LEANNA_REGISTRY` | `data/registry` | Racine du registre d'outils et d'agents créés. |

## Architecture

Le projet est volontairement compact (~700 lignes de Python hors tests). Chaque module a une responsabilité unique :

```
main.py                  Point d'entrée : clients Gemini, assemblage des outils,
                         contexte de démarrage, session Live.
memory.py                Mémoire persistante SQLite (faits + missions).
voice/
  audio.py               Micro et haut-parleur PCM 16 bits, VAD local avec pré-roll
                         et silence final, file bornée, anti-écho half-duplex.
  live_session.py        Boucle de session Gemini Live : envoi/réception audio,
                         appels d'outils hors flux audio, reprise de session
                         (GoAway / coupure réseau), transcription, annonces de missions.
agents/
  worker.py              Agent de travail autonome : boucle planifier → agir → vérifier
                         avec un modèle texte, budget d'étapes et de tokens, retry sur
                         erreurs passagères (429 / 5xx).
  missions.py            Gestionnaire de missions : démarrage, limite de 3 missions
                         simultanées, annulation, persistance, notification de fin.
registry/
  registry.py            Registre des outils et agents créés par Leanna : validation,
                         exécution des tests, approbation vocale, exposition au modèle.
tools/
  builtin.py             Outils de base (fichiers, mémoire, run_python) et répartiteur.
scripts/                 Diagnostic : modèles Live disponibles, sondes de connexion
                         et de compatibilité outils + Google Search.
tests/                   Suite pytest (~35 tests).
```

### Flux d'un tour de conversation

1. Le micro (16 kHz, blocs de 32 ms) passe par un VAD local : seuls les segments parlés, leur pré-roll et 640 ms de silence final sont envoyés. La file asyncio est bornée pour éviter une latence qui s'accumule.
2. `voice/live_session.py` envoie l'audio au modèle Live et reçoit l'audio de réponse, joué sur le haut-parleur (24 kHz) via un tampon partagé avec verrou.
3. Si le modèle demande un **appel d'outil**, celui-ci s'exécute dans une tâche asyncio séparée : un outil lent ne bloque ni le son ni la réception.
4. Une **mission terminée** dépose un message dans une *inbox* ; l'annonce au modèle attend 1,5 s de silence des deux côtés, pour ne pas couper la conversation.
5. Les transcriptions entrantes sont conservées en mémoire (200 derniers fragments) : c'est ce qui permet de vérifier qu'un « oui » a bien été dit à voix haute.

### Choix techniques notables

- **Reprise de session** : à chaque message `GoAway` du serveur (ou coupure réseau), Leanna se reconnecte avec le dernier *jeton de reprise* — la conversation continue sans que vous ne le remarquiez. Après 2 échecs, le jeton est abandonné (il est peut-être périmé).
- **Compression de contexte** : la fenêtre glissante est activée, sinon la session Live s'arrête quand la fenêtre de contexte est pleine.
- **Version d'API `v1alpha`** pour le client Live (indisponible en `v1beta` au moment du développement), configurable dans `main.py`.
- **Timeout de 60 s** sur les appels du modèle texte : sans délai, un appel qui ne revient jamais bloquerait la mission indéfiniment.
- **Signatures de pensée** : les réponses d'outil renvoient le contenu du candidat tel quel, pour conserver les signatures exigées par Gemini 3.

## Outils disponibles

Leanna dispose à chaque session des outils suivants, selon la configuration :

| Outil | Disponibilité | Description |
|---|---|---|
| `read_file` | toujours | Lit un fichier de l'espace de travail (chemins hors de la racine refusés). |
| `write_file` | toujours | Crée ou remplace un fichier de l'espace de travail. |
| `list_files` | toujours | Liste les fichiers de l'espace de travail. |
| `remember` | toujours | Mémorise durablement un fait (SQLite). |
| `recall` | toujours | Retrouve des faits par mots-clés, ou liste les plus récents. |
| `run_python` | si `LEANNA_ALLOW_PYTHON=1` | Exécute un script Python isolé (voir ci-dessous) et renvoie sa sortie. |
| `delegate_mission` | toujours | Confie une tâche à un agent en arrière-plan. |
| `mission_status` | toujours | État des missions (les 10 dernières). |
| `cancel_mission` | toujours | Annule une mission en cours. |
| `list_tools` / `call_tool` | toujours | Liste / exécute les outils créés par Leanna. |
| `create_tool` | si `LEANNA_ALLOW_PYTHON=1` | Fabrique un nouvel outil (code + test, approbation vocale). |
| `approve_tool` | Leanna uniquement (jamais les agents) | Approuve un outil après un « oui » à voix haute. |
| `create_agent` / `list_agents` | toujours | Définit / liste des agents spécialisés réutilisables. |
| Google Search | toujours (session Live) | Recherche web intégrée au modèle Live. |

Les agents de travail ont accès aux mêmes outils **sauf** `approve_tool` (réservé à Leanna), la recherche web (non vérifiée avec le modèle texte, voir `scripts/probe_tools.py`) et — selon l'agent — un sous-ensemble défini dans sa fiche.

## Missions et agents

### Mission

Une **mission** est une tâche confiée à un agent de travail qui tourne en arrière-plan, dans le même processus :

- Le modèle Live appelle `delegate_mission` avec un objectif autonome (« goal ») — Leanna répond immédiatement à l'utilisateur et continue la conversation.
- L'agent (`agents/worker.py`) suit une boucle **planifier → agir (outils) → vérifier**, avec des garde-fous : 15 étapes maximum, 200 000 tokens maximum par mission, retry automatique (2/4/8 s) sur les erreurs 429 et 5xx.
- À la fin, le compte rendu est **persisté dans SQLite** et annoncé à voix haute par Leanna dès que la conversation est calme.
- Limite de **3 missions simultanées** (garde-fou de coût). `cancel_mission` annule une mission en cours.

Une mission « en cours » trouvée au démarrage est marquée « interrompue » : elle appartenait à un processus mort. Les missions survivent donc aux redémarrages (état consultable, pas reprise automatique).

### Agent spécialisé

`create_agent` enregistre un profil réutilisable (`data/registry/agents/<nom>.json`) contenant des **instructions** propres au rôle et une **liste d'outils autorisés** — tout autre appel d'outil est refusé au moment de l'exécution. Exemple : un agent « rédacteur » limité à `read_file`, `write_file` et `recall`, chargé de respecter un style donné.

## Auto-création d'outils (registre)

C'est la capacité la plus singulière de Leanna : elle peut étendre ses propres outils en cours de conversation.

```
create_tool (nom, description, paramètres, code, test)
   │  écrit data/registry/tools/<nom>.py, <nom>_test.py, <nom>.json
   ▼
Exécution automatique du test dans un processus Python isolé
   │  réussi → statut « en attente d'approbation »
   │  échoué → statut « rejeté », l'outil n'est pas proposé
   ▼
Leanna décrit l'outil à l'utilisateur et lui demande son accord
   ▼
approve_tool — vérifie qu'un « oui » a été dit à voix haute
   dans les 60 dernières secondes (et pas de « non » entre-temps)
   ▼
Statut « approuvé » → l'outil est exécutable via call_tool
```

Points de conception :

- **Le test d'abord** : aucun outil n'atteint l'étape d'approbation sans avoir passé ses `assert`. Le test tourne dans un processus séparé (`python -E -s`), ce qui isole le code généré du processus principal.
- **Approbation vocale** : le « oui » est vérifié sur la transcription réelle des paroles de l'utilisateur, et seulement depuis le moment de la proposition (fenêtre de 60 s). Les agents ne peuvent jamais approuver.
- **Noms contrôlés** : `^[a-z][a-z0-9_]{1,40}$`, et les noms des outils de base sont réservés.
- **Exécution cloisonnée** : `call_tool` lance l'outil dans un processus `python -I` minimal (environnement vidé, donc `GEMINI_API_KEY` absente, timeout de 30 s, les enfants sont tués au timeout).

## Données et persistance

Tout ce que Leanna sait se trouve dans `data/` (personnalisable par variables d'environnement) :

| Chemin | Contenu |
|---|---|
| `data/leanna.db` | SQLite : table `facts` (mémoire longue durée) et table `missions` (numéro, objectif, agent, statut, compte rendu). |
| `data/registry/tools/` | Outils créés : `<nom>.py`, `<nom>_test.py`, `<nom>.json` (métadonnées et statut d'approbation). |
| `data/registry/agents/` | Agents créés : `<nom>.json` (instructions + outils autorisés). |
| `workspace/` | Espace de travail fichiers, seule zone que Leanna peut lire/écrire avec ses outils fichiers. |

Supprimer `data/` remet Leanna à zéro (mémoire, missions, outils et agents créés). La base SQLite est créée automatiquement au premier lancement.

## Tests

```bash
uv run pytest
```

La suite couvre chaque module en isolement : boucle de l'agent de travail (arrêt sur réponse finale, limites d'étapes et de tokens, retry), cycle de vie des missions (achèvement, annulation, persistance au redémarrage, annonce différée jusqu'au silence), tampon audio (complètement par du silence, vidage à l'interruption), sécurité des chemins de l'espace de travail, mémoire SQLite, reprise de session Live et quota, cycle complet du registre (création → test échoué → rejet, approbation vocale obligatoire, noms réservés refusés, agents restreints à leurs outils).

## Scripts de diagnostic

```bash
# Lister les modèles accessibles avec votre clé qui supportent l'API Live
uv run python scripts/list_live_models.py

# Tester une connexion Live (réponse audio) sur un ou plusieurs modèles candidats
uv run python scripts/probe_live.py [modèle ...]

# Vérifier que le modèle Live accepte outils + Google Search ensemble
uv run python scripts/probe_tools.py
```

Ces scripts ont servi à choisir les modèles par défaut ; réexécutez-les si votre offre ou les noms de modèles changent.

## Sécurité et limites connues

À connaître avant d'utiliser Leanna :

- **`run_python` et `create_tool` ne sont pas des bac à sable.** Le code exécuté tourne dans un processus dont on a seulement vidé l'environnement (la clé API n'y figure pas) et borné dans le temps ; il peut lire tout le disque. C'est pourquoi ces fonctions sont désactivées par défaut (`LEANNA_ALLOW_PYTHON`) et commentées comme telles dans le code — passer à un conteneur (Docker) avant d'exposer Leanna à des contenus non fiables.
- **Espace de travail cloisonné, pas verrouillé** : les outils `read_file`/`write_file` refusent les chemins hors de `workspace/`, mais ce confinement ne vaut que pour ces deux outils.
- **L'approbation vocale repose sur la transcription** : elle est robuste en usage normal, mais reste un mécanisme logiciel, pas une garantie cryptographique.
- **Latence variable** : le VAD utilise un seuil énergétique initial (`VOICE_THRESHOLD = 450`) avec estimation adaptative du bruit ; à calibrer selon le micro si des syllabes sont coupées ou si le bruit ambiant déclenche l'envoi.
- **Outil en cours pendant une reconnexion** : sa réponse est perdue et Leanna peut attendre en silence (limite connue, documentée dans le code).
- **Recherche web indisponible pour les agents de travail** : faute d'avoir pu vérifier outils + Google Search ensemble sur le modèle texte (quota) ; à ajouter dès que `scripts/probe_tools.py` passe.
- **Mémoire par mots-clés** : `recall` filtre par `LIKE` ; prévoir des embeddings si la mémoire dépasse quelques centaines de faits.
- Le nom des modèles par défaut (`gemini-3.1-flash-live-preview`, `gemini-3.8-flash`) correspond aux modèles disponibles au moment du développement ; ajustez `GEMINI_LIVE_MODEL` / `GEMINI_WORKER_MODEL` si nécessaire.
