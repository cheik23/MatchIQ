# Moteur de collecte de données MatchIQ

**Branche de travail :** `feat/whoscored-data-collector`  
**Statut :** moteur de staging et premier collecteur incrémental implémentés ; pilote réseau local à exécuter.  
**Portée :** collecte brute, traçabilité et contrôle. Aucune importation automatique dans les tables canoniques ou le moteur de prédiction.

## 1. Architecture

1. Un connecteur par fournisseur, avec contrats explicites et paramètres validés.
2. Une collecte bornée par compétition, saison et journée.
3. Un stockage brut SQLite indépendant de `backend/matchiq.sqlite3`.
4. Une empreinte SHA-256 par observation afin de conserver les changements et dédupliquer les réponses identiques.
5. Une provenance obligatoire : source, URL, licence, attribution, identifiant externe et date de collecte.
6. Des checkpoints séparés par source, jeu de données et périmètre.
7. Une étape future de réconciliation vers les identifiants canoniques, qui n'est pas activée par ce chantier.

## 2. Stockage isolé

Module : `backend/app/collection_engine.py`  
Catalogue de couverture : `backend/app/collection_catalog.py`

Les collecteurs CLI utilisent des fichiers distincts par source :
- OpenLigaDB : `~/.local/state/matchiq/openligadb-staging.sqlite3`
- StatsBomb recherche : `~/.local/state/matchiq/statsbomb-research-staging.sqlite3`

Variables :
- `MATCHIQ_OPENLIGADB_STAGING_DB` : chemin du staging OpenLigaDB.
- `MATCHIQ_STATSBOMB_STAGING_DB` : chemin du staging StatsBomb.
- `MATCHIQ_STAGING_DB` : chemin par défaut du moteur générique.
- `XDG_STATE_HOME` : répertoire racine alternatif du moteur générique.

Le moteur refuse explicitement un chemin identique à la base principale indiquée par `MATCHIQ_DB_PATH` (ou à `backend/matchiq.sqlite3` par défaut).

Tables :
- `collection_runs` : état et métriques des exécutions.
- `raw_observations` : JSON brut, hash, source, licence et attribution.
- `collection_checkpoints` : curseurs de synchronisation.

Ne configure jamais le chemin de staging sur la base historique MatchIQ. Le moteur ne connaît pas les tables `matches`, `historical_matches` ou les tables de prédiction : il ne peut donc pas les modifier accidentellement.

## 3. Connecteur OpenLigaDB

Module : `backend/app/openligadb_collector.py`  
Commande : `scripts/collect_openligadb.py`  
Licence annoncée par la documentation officielle : ODbL 1.0.  
Attribution stockée : OpenLigaDB.

La documentation officielle expose notamment :
- catalogue des ligues et sports ;
- groupes/journées d'une saison ;
- équipes d'une saison ;
- calendrier complet ou par journée ;
- date de dernière modification d'une journée ;
- classement de ligue et classement de groupe ;
- liste des buteurs ;
- types de résultats ;
- détail d'un match.

**Limites :** OpenLigaDB est une source communautaire, principalement connue pour ses résultats et compétitions contributives. Ce n'est pas un fournisseur de statistiques Opta, d'événements détaillés, de xG ou de tracking physique. La présence d'un endpoint ne garantit pas que chaque ligue/saison dispose de données complètes.

### Cadence et synchronisation

La documentation officielle annonce une limite technique de 60 requêtes par minute et demande de limiter les appels. Le collecteur impose au minimum 2 secondes entre les requêtes (environ 29 appels/minute au maximum), met en cache les réponses répétées, utilise les dates de modification par journée et ne relance pas automatiquement les requêtes en erreur.

Un HTTP 429 arrête la collecte ; il n'est pas interprété comme une réponse vide.

### Utilisation

Découvrir les compétitions football disponibles pour une saison :

```bash
python scripts/collect_openligadb.py --discover --season 2026
```

Collecter une saison :

```bash
python scripts/collect_openligadb.py --league bl1 --season 2026
```

Inclure un appel de détail par match modifié (plus lent) :

```bash
python scripts/collect_openligadb.py --league bl1 --season 2026 --match-details
```

Forcer le rechargement de toutes les journées :

```bash
python scripts/collect_openligadb.py --league bl1 --season 2026 --full-refresh
```

Pour isoler davantage le pilote :

```bash
python scripts/collect_openligadb.py --league bl1 --season 2026 --staging-db /tmp/matchiq-openligadb-pilot.sqlite3
```


## 4. StatsBomb Open Data — événements et lineups

Module : `backend/app/statsbomb_collector.py`  
Commande : `scripts/collect_statsbomb_open_data.py`

Le dépôt StatsBomb décrit les fichiers suivants :
- `competitions.json` : catalogue des compétitions et saisons ;
- `matches/{competition_id}/{season_id}.json` : calendrier et résultats du couple compétition/saison ;
- `events/{match_id}.json` : séquence d'événements du match ;
- `lineups/{match_id}.json` : compositions et joueurs ;
- `three-sixty/{match_id}.json` : données 360 pour une sélection de matchs seulement.

Le collecteur conserve les JSON complets en staging et ne remplace pas les identifiants fournisseur par des identifiants MatchIQ. Cela permet d'analyser les actions (passes, tirs, conduites, pressings, duels, coordonnées, qualificateurs, etc.) sans perdre les champs originaux. Les données 360 sont facultatives et peuvent être absentes pour un match.

Le README StatsBomb indique que certaines compétitions sont publiées pour les projets de recherche et l'analyse football. Il demande de citer StatsBomb et d'utiliser son logo lorsqu'une recherche/analyse basée sur ces données est publiée ou partagée. Ce dépôt n'établit pas à lui seul un droit commercial général. Le collecteur est prévu pour un usage de recherche privé ; ne pas redistribuer les JSON ni utiliser ce dataset dans un produit commercial sans examiner les conditions StatsBomb applicables.

Lister les compétitions/saisons publiées :

```bash
python scripts/collect_statsbomb_open_data.py --list
```

Collecter une compétition/saison (les identifiants doivent provenir du catalogue) :

```bash
python scripts/collect_statsbomb_open_data.py --competition-id 2 --season-id 27
```

Ajouter les données 360 disponibles :

```bash
python scripts/collect_statsbomb_open_data.py --competition-id 2 --season-id 27 --with-360
```

La collecte demande les fichiers d'événements et de lineups pour chaque rencontre disponible. Elle est donc plus volumineuse et plus lente que la collecte de scores OpenLigaDB.

## 5. WhoScored : connecteur sous licence uniquement

WhoScored publie des pages de compétitions, calendriers, classements, statistiques joueurs/équipes, profils, statistiques d'arbitres, centres de matchs et événements.

Cependant, ses [conditions officielles](https://www.whoscored.com/termsofuse) indiquent que la copie, le téléchargement, la reproduction ou la réutilisation des statistiques et autres contenus nécessitent une licence officielle. Par conséquent :
- pas de scraper direct qui télécharge massivement les pages WhoScored ;
- pas de contournement de CAPTCHA, blocage ou contrôle d'accès ;
- pas d'importation ou de redistribution d'informations WhoScored sans droit vérifié ;
- la couverture de chaque champ devra être mesurée après autorisation.

Le module `backend/app/whoscored_provider.py` est un client d'un service tiers API.SH, et non une API officielle WhoScored ni un scraper direct. Il est désactivé par défaut, ne s'exécute pas sans clé et budget positif, et ne doit être activé qu'après vérification écrite des droits de collecte et de réutilisation.

## 6. Autres sources et couverture

| Source | Données pertinentes | Statut dans MatchIQ |
|---|---|---|
| OpenLigaDB | Calendriers, résultats, classements, équipes, buteurs, informations de matchs | Collecteur incrémental ajouté |
| StatsBomb Open Data | Événements détaillés, lineups, identifiants, coordonnées d'actions et 360 pour certains matchs | Collecteur de recherche ajouté ; disponibilité limitée aux matchs publiés et conditions de recherche/attribution à respecter |
| ESPN | Calendriers et résultats pour certaines compétitions | Connecteur existant |
| OpenFootball | Données historiques de calendriers/résultats selon les dépôts | Connecteurs/imports existants |
| WhoScored via API.SH | Endpoints de compétitions, matchs, profils et statistiques annoncés par un tiers | Client optionnel existant ; droits de collecte et de réutilisation à vérifier, reste désactivé |
| WhoScored direct | Pages publiques détaillées | Pas de téléchargement automatisé sans licence officielle |

Aucune source ne fournit à elle seule tous les champs. En particulier, coordonnées d'événements et séquences d'actions ne sont pas un tracking continu de chaque joueur et du ballon à chaque image.

## 7. Prochaines étapes obligatoires

1. Exécuter le pilote OpenLigaDB dans une base de staging dédiée.
2. Mesurer la couverture réelle, les doublons, les champs nuls et la qualité des identifiants.
3. Ajouter un collecteur événementiel supplémentaire uniquement pour une source dont les conditions couvrent l'usage MatchIQ.
4. Construire un dictionnaire de données commun et une table de correspondance des identifiants fournisseurs.
5. Réconcilier dans un staging analytique temporaire, puis faire valider les conflits.
6. Ne migrer la base principale qu'après tests, sauvegarde vérifiée et autorisation distincte.

## 8. Validation locale

Le catalogue `collection_catalog.py` associe des champs demandés aux sources connues et signale les champs non couverts. Il n'active aucun connecteur et ne donne aucun droit.\n\nLe jeu de tests ciblé couvre le stockage brut, l'empreinte, la déduplication, les checkpoints, le contrôle du débit, la collecte StatsBomb et la reprise incrémentale.

```bash
python -m pytest backend/tests/test_collection_engine.py backend/tests/test_collection_catalog.py backend/tests/test_openligadb_collector.py backend/tests/test_statsbomb_collector.py backend/tests/test_whoscored_provider.py -q
python -m compileall -q backend scripts
```

Pour exécuter toute la suite, utiliser l'environnement du projet et installer les dépendances :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m pytest backend/tests -q
```

Ne pas installer les dépendances dans le Python global/pyenv si l'environnement du projet n'est pas activé.
