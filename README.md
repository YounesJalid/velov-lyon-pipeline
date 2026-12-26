# velov-lyon-pipeline

[![CI](https://github.com/YounesJalid/velov-lyon-pipeline/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/YounesJalid/velov-lyon-pipeline/actions/workflows/ci.yml)

Pipeline de données temps réel sur les stations **Vélo'v** de la Métropole de Lyon : collecte automatique, stockage, analyse SQL, dashboard et prévision de disponibilité à une heure.

> **État du projet (24/12/2026)** : collecte, stockage, analyse SQL, dashboard, alertes, contrôles de qualité et code de prévision sont faits et testés. La collecte a repris le 23/12 après une interruption. L'évaluation de la prévision aura lieu au plus tôt le 21/01/2027, après 28 jours complets de données (du 24/12 au 20/01) ; un jour incomplet repousse cette date. Les éléments marqués « prévu » ne sont pas encore réalisés.

## Objectif

Constituer mon propre historique de disponibilité des stations, l'analyser (taux de remplissage, heures critiques, stations vides/pleines, effet de la météo), puis prévoir le nombre de vélos disponibles dans une station à un horizon d'une heure.

## Source des données

| Élément | Valeur | Vérifié |
|---|---|---|
| Jeu de données | « Stations Vélo'v de la Métropole de Lyon - disponibilités temps réel » (Métropole de Lyon / JCDecaux) | 2026-11-29 |
| Fiches | [data.gouv.fr](https://www.data.gouv.fr/datasets/stations-velov-de-la-metropole-de-lyon-disponibilites-temps-reel), [transport.data.gouv.fr](https://transport.data.gouv.fr/datasets/stations-velov-de-la-metropole-de-lyon-disponibilites-temps-reel) | 2026-11-29 |
| Format | GBFS 2.3 | 2026-11-29 |
| Auto-découverte | `https://download.data.grandlyon.com/files/rdata/jcd_jcdecaux.jcdvelov/gbfs.json` | 2026-11-29 |
| Flux utilisés | `station_information.json` (467 stations), `station_status.json` | 2026-11-29 |
| Licence | Licence Ouverte v2.0 (Etalab), d'après data.gouv.fr ; le flux renvoie aussi vers la [licence ouverte JCDecaux](https://developer.jcdecaux.com/files/Open-Licence-fr.pdf) | 2026-11-29 |
| Fréquence de mise à jour | ~60 s (mesurée : `last_updated` de `station_status` change environ chaque minute) | 2026-11-29 |

La collecte (toutes les 5 minutes) reste bien en dessous de la fréquence de mise à jour du flux.

### Météo

| Élément | Valeur | Vérifié |
|---|---|---|
| Source | [Open-Meteo](https://open-meteo.com/), endpoint `https://api.open-meteo.com/v1/forecast` (sans clé) | 2026-11-30 |
| Conditions | gratuit pour un usage non commercial ; limites : 600 appels/min, 5 000/h, 10 000/jour | 2026-11-30 |
| Licence | CC BY 4.0, attribution obligatoire : *Weather data by [Open-Meteo.com](https://open-meteo.com/)* | 2026-11-30 |
| Point | un seul point au centre de Lyon (45.7578, 4.8320) ; le modèle renvoie le point de grille le plus proche (stocké dans `grid_lat`, `grid_lon`) | 2026-11-30 |
| Variables | `temperature_2m` (°C), `precipitation` (mm/h), `wind_speed_10m` (km/h), `weather_code` (WMO), `cloud_cover` (%) | 2026-11-30 |
| Fréquence | une mise à jour par heure au maximum, faite par la collecte planifiée (2 jours passés + 1 jour de prévision) | |

Limite importante : pour les heures passées, cet endpoint renvoie des **sorties de modèle météo** (prévisions archivées), pas des mesures de station. Un seul point est utilisé pour toute la métropole.

## Architecture

| Étape | État |
|---|---|
| Structure du projet et configuration | fait |
| Collecteur GBFS (validation, retries, logs) | fait |
| Stockage DuckDB sans doublons | fait |
| Planification : Planificateur de tâches Windows | fait |
| Planification : kit VM Linux (minuteurs systemd, `deploy/linux`) | fait |
| Rapatriement des données de la VM (`pull_vm_data.ps1`, `velov-snapshot`) | fait |
| Alertes de collecte (`velov-alert`) | fait |
| Contrôles de qualité des données (`velov-quality`) | fait |
| CI GitHub Actions (pytest + ruff) | fait |
| Météo Open-Meteo | fait |
| Transformations SQL | fait |
| Notebook d'exploration | première analyse faite sur 29 relevés (conclusions provisoires, à réécrire avec plus de données) |
| Dashboard Streamlit (5 onglets, source VM par défaut) | fait |
| Démo sur données figées (`demo/`) | prête en local, déploiement prévu |
| Prévision : jeu d'apprentissage et baselines (`velov-forecast`) | fait (démo technique, non concluante avant 4 semaines de données) |
| Prévision : modèle gradient boosting (`velov-forecast --model`) | code fait ; évaluation au plus tôt le 21/01/2027, après 28 jours complets de données |
| Chiffres de la section Résultats (`velov-results`) | fait (à relancer sur 4 semaines de données) |

## Modèle de données

Base DuckDB locale (`data/velov.duckdb`), schéma dans [`schema.sql`](src/velov_pipeline/storage/schema.sql). Toutes les dates sont en UTC.

| Table | Contenu | Clé |
|---|---|---|
| `stations` | caractéristiques des stations (nom, position, capacité), mises à jour en place | `station_id` |
| `station_status` | un relevé par station et par version du flux | `(station_id, feed_last_updated_utc)` |
| `collection_runs` | journal de chaque exécution du collecteur (succès ou erreur) | `run_id` |
| `weather_hourly` | météo horaire Open-Meteo, heures récentes réécrites à chaque mise à jour | `time_utc` |
| `v_status_weather` (vue) | relevés + météo de l'heure correspondante (`LEFT JOIN`, météo `NULL` si absente) | |

Choix de la clé de `station_status` : `last_reported` n'est **pas** utilisé comme clé, car une vérification sur le flux réel (2026-11-29) a montré que les compteurs d'une station peuvent changer sans que `last_reported` ne change (36 stations sur 467 en ~2 minutes).

## Indicateurs (vues SQL)

Définies dans [`transforms.sql`](src/velov_pipeline/storage/transforms.sql), recréées à chaque ouverture de la base, testées sur des relevés synthétiques ([`test_transforms.py`](tests/test_transforms.py)).

| Vue | Contenu |
|---|---|
| `v_station_fill` | un relevé par ligne : taux de remplissage, état (`vide`, `pleine`, `normal`, `hors_service`), heure locale, jour ISO, `semaine`/`weekend` |
| `v_hourly_profile` | par station × type de jour × heure locale : remplissage moyen, part du temps vide, part du temps pleine |
| `v_empty_full_episodes` | un épisode vide ou plein par ligne : début, fin, durée, nombre de relevés, épisode en cours ou non, censure (`censored_start` / `censored_end` : épisode collé au début des données, à un trou ou à la fin, dont le début ou la durée réels sont inconnus) |
| `v_station_ranking` | par station : part du temps vide/pleine, heure la plus critique, nombre d'épisodes |

Définitions retenues et pourquoi :

| Notion | Définition | Raison |
|---|---|---|
| Taux de remplissage | vélos / (vélos + places libres) | Mesure ce que voit l'usager à l'instant t. La capacité déclarée ne correspond pas à vélos + places + matériel hors service pour ~14 % des stations (constaté le 2026-11-30) ; ce dénominateur reste toujours entre 0 et 1. `NULL` si toutes les bornes sont hors service. |
| En service | `is_installed` et `is_renting` et `is_returning` | Une station fermée n'est ni « vide » ni « pleine » pour l'usager ; elle est exclue des moyennes. |
| Vide / pleine | 0 vélo / 0 place libre, station en service | Définition stricte et standard, facile à comparer. Les compteurs bruts restent disponibles pour tester un seuil plus large (≤ 1). |
| Épisode | relevés consécutifs dans le même état, durée ≥ 15 min (≈ 3 relevés) | Filtre les passages très brefs. Un trou de collecte de plus de 15 min coupe l'épisode : on ne suppose rien sur ce qui n'a pas été observé. |
| Heure locale | conversion UTC → Europe/Paris | Les usages suivent l'heure locale ; la conversion gère l'heure d'été. |

Limites : les profils horaires ne sont représentatifs qu'après plusieurs semaines de collecte ; les trous de collecte (PC éteint) réduisent le nombre de relevés par heure (colonne `n_snapshots`).

## Utilisation

```powershell
velov-collect            # collecte un relevé et l'enregistre dans la base
velov-collect --dry-run  # collecte et affiche un résumé, sans écrire
velov-weather --past-days 7   # rattrapage manuel de la météo (92 jours maximum)
```

### Planification (Windows)

La collecte automatique utilise le Planificateur de tâches Windows (tâche `VelovCollector`, toutes les 5 minutes, sans fenêtre console) :

```powershell
.\scripts\install_scheduled_task.ps1     # créer ou remplacer la tâche
.\scripts\uninstall_scheduled_task.ps1   # supprimer la tâche (la base n'est pas touchée)
velov-check                              # la collecte tourne-t-elle ? (code 0 = OK, 1 = alerte)
```

#### Dossier de déploiement séparé

La tâche planifiée ne tourne **pas** depuis le dossier de développement : elle utilise un second clone du dépôt, qui reste sur `main` et possède son propre environnement Python, sa base et ses logs. Changer de branche ou casser du code en développement n'interrompt donc pas la collecte.

| Dossier | Rôle | Branche |
|---|---|---|
| `velov-lyon-pipeline` | développement | `develop`, `feature/*` |
| `velov-lyon-pipeline-deploy` | collecte planifiée (`data/velov.duckdb`, `logs/`) | `main` uniquement |

Mise en place (une fois) :

```powershell
git clone https://github.com/YounesJalid/velov-lyon-pipeline.git ..\velov-lyon-pipeline-deploy
cd ..\velov-lyon-pipeline-deploy
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\scripts\install_scheduled_task.ps1    # la tâche pointe vers ce dossier
```

Après chaque fusion dans `main` : `.\scripts\update_deployment.ps1` (depuis le dossier de déploiement). Le script met la tâche en pause, fait un `git pull --ff-only`, réinstalle le package, puis relance la tâche. Une tâche déjà désactivée (par exemple après le passage de la collecte sur une VM Linux) reste désactivée : le script ne relance que ce qu'il a lui-même mis en pause.

Pour lire les données collectées depuis le dossier de développement (notebook, dashboard) : DuckDB n'autorise qu'**un seul processus écrivain, ou plusieurs lecteurs, mais pas les deux en même temps**. Une connexion laissée ouverte, même en lecture seule, fait donc échouer la collecte suivante (l'échec apparaît dans `logs/collector.log` et comme trou dans `velov-check`). Deux bonnes pratiques :

- ouvrir en lecture seule, interroger, puis fermer aussitôt (`with duckdb.connect(chemin, read_only=True) as con: ...`) ;
- pour une longue session d'analyse, travailler sur une **copie** de la base.

#### Réveil du PC

Par défaut, la tâche peut réveiller le PC en veille pour collecter (`-NoWake` pour l'interdire). Windows ne l'accepte que si le mode d'alimentation autorise les minuteries de réveil, en général sur secteur mais pas sur batterie.

### Planification (Linux, machine toujours allumée)

Pour une collecte 24 h/24, sans dépendre du PC : une petite VM gratuite (ou un Raspberry Pi) avec le kit [`deploy/linux`](deploy/linux). Le minuteur systemd lance `velov-collect` toutes les 5 minutes, sans droits administrateur.

```bash
sudo apt install -y git python3 python3-venv     # si absents (Debian/Ubuntu)
curl -fsSL https://raw.githubusercontent.com/YounesJalid/velov-lyon-pipeline/main/deploy/linux/install.sh | bash
sudo loginctl enable-linger "$USER"              # garder le minuteur actif après déconnexion SSH
systemctl --user list-timers velov-collector.timer
```

Le script est idempotent : le relancer met à jour le code (`git merge --ff-only`) et réinstalle le package. Il est testé à chaque modification par le workflow [`deploy-kit.yml`](.github/workflows/deploy-kit.yml) sur une machine Ubuntu.

Migration depuis le PC (une seule fois, pour garder l'historique) :

1. arrêter la tâche Windows : `scripts\uninstall_scheduled_task.ps1` (la base n'est pas supprimée) ;
2. copier `velov-lyon-pipeline-deploy\data\velov.duckdb` vers `~/velov-lyon-pipeline/data/` sur la VM (`scp`) ;
3. lancer `install.sh` sur la VM, puis vérifier avec `velov-check`.

Ne jamais laisser les deux collecteurs actifs en même temps : on obtiendrait deux bases séparées.

### Alertes de collecte

`velov-alert` prévient quand la collecte s'arrête (dernier succès il y a plus de 15 min), puis quand elle reprend. Il signale aussi un trou refermé entre deux vérifications. Un fichier d'état (`data/alert_state.json`, hors Git) évite les doublons : un seul message par panne, puis un rappel toutes les 6 h tant qu'elle dure. `velov-alert --summary` envoie un résumé quotidien (le diagnostic de `velov-check`).

Sur Linux, `install.sh` installe deux minuteurs : vérification toutes les 10 minutes (décalée des collectes) et résumé à 7 h, heure de Paris. Sans canal configuré, les messages s'écrivent seulement dans le journal du service (`journalctl --user -u velov-alert`). Pour les recevoir sur le téléphone, renseigner dans `.env` (jamais commité) l'un des canaux :

```bash
VELOV_ALERT_CHANNEL=discord
VELOV_ALERT_DISCORD_WEBHOOK_URL=...    # Discord : Paramètres du salon > Intégrations > Webhooks
# ou
VELOV_ALERT_CHANNEL=telegram
VELOV_ALERT_TELEGRAM_BOT_TOKEN=...     # bot créé avec @BotFather
VELOV_ALERT_TELEGRAM_CHAT_ID=...
```

### Surveillance externe

`velov-alert` tourne sur la même machine que la collecte : si cette machine s'arrête, il ne peut plus prévenir. Un service extérieur, [Healthchecks.io](https://healthchecks.io/) (offre gratuite), couvre ce cas. Il reçoit un ping après chaque collecte réussie et envoie un e-mail quand les pings s'arrêtent (période de 5 min, délai de grâce de 15 min).

L'URL de ping est secrète. Elle reste sur la machine de collecte, dans `~/.config/velov/ping.env` (`chmod 600`), jamais dans le dépôt :

```bash
VELOV_PING_URL=...
```

Le ping s'ajoute au service sans modifier le kit, dans `~/.config/systemd/user/velov-collector.service.d/ping.conf` :

```ini
[Service]
EnvironmentFile=-%h/.config/velov/ping.env
ExecStartPost=-/usr/bin/curl -fsS -m 10 --retry 3 ${VELOV_PING_URL}
```

Puis recharger la configuration : `systemctl --user daemon-reload`. Le ping n'est pas envoyé si la collecte échoue, et un ping en échec ne fait pas échouer la collecte.

### Contrôles de qualité des données

`velov-alert` vérifie que la collecte tourne ; `velov-quality` vérifie que les données collectées sont plausibles, sur les 24 dernières heures (`--hours` pour changer la fenêtre). Toutes les requêtes sont en lecture seule.

| Contrôle | Avertissement | Erreur |
|---|---|---|
| Bornes des relevés : compteur négatif, mécaniques + électriques ≠ vélos, date de relevé dans le futur, station inconnue | – | au moins 1 relevé |
| Vélos + bornettes > capacité + 2 (stations de capacité connue) | > 1 % des relevés | > 5 % |
| Écart du nombre de stations par relevé à la médiane | > 2 % | > 20 % |
| Stations absentes des 30 dernières minutes du flux | au moins 1 | – |
| Stations rejetées à l'ingestion | > 1 % | > 10 % |
| Retard du flux GBFS (publication → lecture) | > 10 min | > 30 min |
| Station en service aux compteurs inchangés sur toute la fenêtre (≥ 100 relevés) | au moins 1 | – |
| Âge de la dernière récupération météo | > 3 h | > 12 h |
| Heures complètes sans météo | ≥ 1 | ≥ 6 |
| Météo hors bornes physiques (valeur manquante : avertissement) | valeur manquante | hors bornes |

Les seuils sont des valeurs initiales, calibrées sur les données réelles du 1er décembre 2026 (112 544 relevés : 0 valeur impossible, 3 dépassements de capacité, retard du flux de 87 s au plus). Ils seront revus avec plus d'historique. Sont volontairement absents :

- les doublons : la clé primaire (station, version du flux) les rend impossibles ;
- vélos + bornettes + désactivés < capacité : c'est le cas de 23 % des relevés réels, la capacité déclarée n'est pas une somme exacte ;
- les stations muettes depuis plus de 24 h (9 stations, dont 6 depuis plus d'un an) : comportement connu du flux, affiché pour information seulement ;
- les trous et échecs de collecte, déjà couverts par `velov-check` et `velov-alert`.

Codes de sortie : `0` aucune erreur, `1` au moins une erreur (ou un avertissement avec `--strict`), `2` base absente ou illisible. `--json` donne une sortie lisible par un programme. Le résumé quotidien de `velov-alert --summary` inclut une section « Qualité des données » qui liste seulement les contrôles en défaut ; si les contrôles échouent, le résumé part quand même.

`velov-alert --dry-run` affiche les messages sans rien envoyer ni enregistrer. Codes de sortie : `0` collecte saine, `1` collecte en panne, `2` envoi impossible (nouvel essai au passage suivant). Les erreurs d'envoi n'affichent jamais l'URL du webhook ni le jeton.

Limites connues de l'option Windows : pas de collecte quand le PC est éteint, en veille ou sans session ouverte. `velov-check` liste les trous de collecte. Pour une collecte continue, utiliser le kit VM Linux décrit plus haut.

Codes de sortie de `velov-collect` : `0` succès, `1` échec de collecte (réseau, flux invalide ; enregistré dans `collection_runs`), `2` erreur de base de données. Les logs sont écrits dans `logs/collector.log` (heure locale de la machine).

## Dashboard

Application Streamlit en lecture seule sur la copie d'analyse (`data/analysis.duckdb`) :

```powershell
python -m pip install -e ".[dashboard]"
velov-dashboard            # http://localhost:8501
```

| Onglet | Contenu |
|---|---|
| Carte | état de chaque station au dernier relevé (vide, pleine, normal, hors service) |
| Heures critiques | part des stations vides et pleines par heure, semaine ou week-end |
| Une station | profil horaire de remplissage et épisodes observés en entier |
| Classement | stations les plus souvent vides ou pleines, heure la plus critique |
| Météo & collecte | remplissage moyen par tranche de température et pluie / sans pluie ; collectes par jour et contrôles de `velov-quality` |

L'onglet météo est **descriptif** : il ne neutralise ni l'heure de la journée ni le jour de la semaine, qui pèsent bien plus que la météo, et il ne repose encore que sur quelques heures observées. Une tranche n'est affichée qu'avec au moins 3 heures distinctes (les relevés d'une même heure ne sont pas indépendants). Aucune conclusion n'est tirée tant que l'historique est court.

Le bouton « Rafraîchir les données » recopie la base de production (lecture seule une fraction de seconde).

Si le collecteur tourne sur une VM Linux (voir `deploy/linux/install.sh`), `scripts\pull_vm_data.ps1` rapatrie ses données par SSH : copie cohérente faite sur la VM avec `velov-snapshot`, téléchargement vers `data\vm\velov.duckdb`, puis rafraîchissement de `data\analysis.duckdb`. La base de production de la VM n'est jamais modifiée.

```powershell
$env:VELOV_VM_HOST = "<adresse de la VM>"
.\scripts\pull_vm_data.ps1 -KeyPath "$env:USERPROFILE\.ssh\<clé privée>"
```

Le bouton « Rafraîchir les données » et `velov-snapshot` utilisent automatiquement ce miroir s'il existe (sinon l'ancien dossier de déploiement du PC) ; la barre latérale affiche la source utilisée et sa date de modification. `VELOV_ANALYSIS_SOURCE_DB` force une autre source. Les stations fermées, figées ou ateliers sont exclues, avec les mêmes critères que le notebook. Par défaut, `velov-dashboard` n'est accessible que depuis ce PC (`localhost`) et n'envoie aucune statistique d'usage à Streamlit.

### Démo sur données figées

`demo/streamlit_app.py` affiche le même dashboard sur un petit extrait figé, sans lien avec la VM de collecte. Un bandeau donne la période couverte : ce n'est pas du temps réel. Un déploiement en ligne est prévu.

```powershell
python -m pip install -r demo\requirements.txt
streamlit run demo/streamlit_app.py
```

L'extrait (`demo/extract/*.parquet`, 5 Mo maximum) contient tous les relevés de la période, sans l'adresse des stations ni le détail des erreurs de collecte. La base DuckDB est reconstruite à partir de ces fichiers au démarrage. Pour régénérer l'extrait depuis une copie de la base (jours à l'heure de Paris, fin exclue) :

```powershell
python -m velov_pipeline.demo_extract --source <copie.duckdb> --start 2026-12-24 --end 2026-12-26
```

Sources des données : Métropole de Lyon / JCDecaux (Licence Ouverte v2.0) et Open-Meteo (CC BY 4.0).

## Exploration (notebook)

Le notebook [`01_exploration.ipynb`](notebooks/01_exploration.ipynb) travaille sur une **copie** de la base de production, jamais sur la base elle-même (une connexion ouverte bloquerait la collecte) :

```powershell
python -m pip install -e ".[notebook]"
velov-snapshot                      # copie la base source (miroir VM ou déploiement PC) vers data/analysis.duckdb
python -m jupyter lab               # lancer Jupyter avec le Python du venv
```

Le notebook [`02_resultats.ipynb`](notebooks/02_resultats.ipynb) régénère les chiffres et les graphiques de la section Résultats (relevés par heure avec les trous de collecte, tableau MAE/RMSE de la prévision), avec les mêmes fonctions que `velov-results`. Paramètres en tête (`DB_PATH`, `GAP_MIN`, `WITH_MODEL`) ; aucune conclusion n'y est écrite d'avance. Il complète `01_exploration.ipynb` sans le remplacer.

`velov-snapshot` ouvre la base source en lecture seule une fraction de seconde, copie tables et vues, et réessaie si le collecteur est en train d'écrire. Chemins configurables : `VELOV_ANALYSIS_SOURCE_DB`, `VELOV_ANALYSIS_DB_PATH`.

## Prévision (baselines)

Objectif : prévoir le nombre de vélos d'une station dans une heure. Avant tout modèle, `velov-forecast` construit le jeu d'apprentissage et mesure deux prévisions de référence, qu'un modèle devra battre :

```powershell
velov-snapshot          # rafraîchir la copie d'analyse
velov-forecast          # ou --json ; --horizon-min, --slot-min, --test-share, --db
python -m pip install -e ".[ml]"
velov-forecast --model # ajoute le modèle au tableau
```

- **Jeu d'apprentissage** : relevés regroupés par créneau de 15 min (dernier relevé du créneau). Cible : vélos disponibles dans le créneau situé 1 h plus tard. Si ce créneau n'a pas été collecté, la ligne est écartée (aucune interpolation). Station en service aux deux instants, mêmes exclusions que le dashboard. Variables : heure locale, jour de la semaine, vélos et places actuels, température et pluie de l'heure (sorties de modèle Open-Meteo).
- **Découpage temporel sans fuite** : une coupure, placée à 80 % de la période, sépare l'apprentissage (cibles connues avant la coupure) du test (origines après la coupure). Rien d'observé après la coupure ne sert à l'apprentissage ; un test le vérifie.
- **Baselines** : *persistance* (autant de vélos que maintenant) et *moyenne station x heure* (moyenne de la cible sur l'apprentissage par station, heure locale et semaine/week-end ; à défaut moyenne de la station, puis persistance). Métriques : MAE et RMSE en nombre de vélos.

- **Modèle** (`--model`, extra `[ml]` : scikit-learn) : `HistGradientBoostingRegressor`, paramètres par défaut, graine fixe, sans réglage. Mêmes données, même coupure et mêmes métriques que les baselines. Variables : vélos et places actuels, heure de la cible (sinus/cosinus), jour, week-end, météo, et les deux moyennes ci-dessus calculées sur l'apprentissage. La station n'est pas une variable catégorielle (plus de 255 stations, limite du modèle) : les moyennes la remplacent. Limite : sur l'apprentissage, ces moyennes incluent la cible de la ligne, ce qui peut rendre le modèle trop confiant quand l'historique est court. Une variable vide sur toute la période d'apprentissage (météo absente) est ignorée.

Codes de sortie : `0` évaluation faite, `1` pas assez de données, `2` base absente ou illisible (ou scikit-learn absent avec `--model`). En dessous de 28 jours de données, la sortie l'indique : **démo technique, non concluante**. Une seule saison est couverte ; le modèle final sera évalué sur environ 4 semaines de données (choix fait pour finir plus tôt), sans saisonnalité annuelle.

## Installation

Prérequis : Python 3.11 ou plus récent.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Extras facultatifs, à combiner (ex. `".[dev,dashboard,ml]"`) :

| Extra | Contenu | Pour |
|---|---|---|
| `dev` | pytest, ruff | tests et qualité du code |
| `dashboard` | Streamlit | `velov-dashboard` |
| `notebook` | JupyterLab, matplotlib, pandas | notebooks d'exploration et de résultats |
| `ml` | scikit-learn | `velov-forecast --model`, `velov-results --model` |

Configuration facultative : copier `.env.example` en `.env` et modifier les valeurs voulues.

## Tests et qualité

```powershell
pytest
ruff check .
ruff format --check .
```

Les tests n'appellent jamais le réseau : les réponses de l'API sont simulées.

## Structure du dépôt

```
src/velov_pipeline/   code du pipeline (package Python)
tests/                tests pytest
notebooks/            exploration (01) et résultats (02)
scripts/              scripts d'exploitation (planification, vérifications, copie depuis la VM)
demo/                 démo publique : point d'entrée, dépendances et extrait figé
deploy/linux/         installation de la collecte sur une VM Linux (minuteurs systemd)
data/                 base DuckDB locale (ignorée par Git)
logs/                 journaux du collecteur (ignorés par Git)
```

## Résultats

### Chiffres

Prévu : à remplir au plus tôt le 21/01/2027, sur au moins 28 jours complets de données (du 24/12 au 20/01), avec la sortie de `velov-results --model` (relue, puis recopiée à la main). Si le modèle ne bat pas la persistance, ce sera écrit tel quel.

| Élément | Valeur |
|---|---|
| Période et jours couverts | prévu |
| Trous de collecte | prévu |
| MAE / RMSE persistance | prévu |
| MAE / RMSE moyenne station x heure | prévu |
| MAE / RMSE gradient boosting | prévu |

### Limites connues

- **Collecte interrompue** : la VM Spot utilisée au départ a été reprise par l'hébergeur, et rien n'a été collecté du 02/12 au 23/12. La collecte a repris le 23/12 sur une VM standard, dans une base neuve. Les anciens relevés sont archivés et ne servent pas à l'évaluation.
- **Une seule saison** : les données d'évaluation couvrent fin décembre et janvier. Les vacances de Noël tombent dans la période d'apprentissage, alors que le test (les 20 % les plus récents) porte sur janvier. Rien ne sera dit sur l'été ni sur l'effet des vacances.
- **Météo approchée** : sorties de modèle Open-Meteo pour un seul point au centre de Lyon, pas des mesures par quartier.
- **Modèle simple** : paramètres par défaut, sans réglage. Ses moyennes par station sont calculées sur l'apprentissage en incluant la cible de chaque ligne, ce qui peut le rendre trop confiant quand l'historique est court.
- **Stations exclues** : ateliers, stations jamais en service ou figées depuis plus de 7 jours ne sont pas analysées.
- **Collecte sur PC** : avec la tâche Windows, pas de relevé quand le PC est éteint ou en veille ; le kit VM Linux évite ce problème.

### Régénérer les chiffres

Les chiffres se régénèrent depuis la copie d'analyse, en lecture seule, avec `velov-results` :

```powershell
velov-snapshot
velov-results --model                              # Markdown à l'écran
velov-results --model --output data/resultats.md   # ou --json ; data/ est ignoré par Git
```

La sortie contient le volume de données (période, jours, relevés, stations), les trous de collecte mesurés sur les relevés réellement présents (seuil `--gap-min`, 15 min par défaut) et le tableau MAE/RMSE de la prévision (`--no-forecast` pour l'omettre). Elle ne dépend que des données : deux exécutions sur la même base donnent le même texte. Sous 28 jours de données, elle commence par « Démo technique, non concluante ». La commande n'écrit jamais dans le README : les chiffres sont relus puis recopiés à la main.

## Licence

Code sous licence MIT. Les données Vélo'v restent soumises à leur propre licence (voir ci-dessus).
