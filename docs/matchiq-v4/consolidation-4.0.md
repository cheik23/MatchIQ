# MatchIQ 4.0 — exploitation, mesure et réconciliation

Date : 2026-11-29. Base : `backend/matchiq.sqlite3`.
Aucun déploiement, aucun paiement, aucun pari réel, aucune suppression
d'historique, aucun commit.

Ce document répond point par point au bilan 3.3. Il ne transforme pas une
donnée absente en donnée inventée : il sépare ce qui a été corrigé, ce qui a
été mesuré, et ce qui reste bloqué par une source externe.

## 1. Résumé exécutif

| Point | État après cette passe |
|---|---|
| Sensibilité Everton | **Corrigée** : 7,4046 % d'EV pour 23,6574 % / 4,54 ; l'ancien 4,8935 % venait de 23,1043 %, pas de 26,6574 % |
| API des décisions | Cache persistant : **23,7–24,3 s à froid, 0,025–0,034 s en cache** sur la même base |
| Résultats | **37 résultats appliqués**, 1 238 confirmés, 1 259 déjà présents |
| Classements | **5 grands championnats actualisés** (PL, SA, PD, BL1, FL1) |
| Réconciliation | 1 674 trous classés : 466 hors couverture, 569 anciens trous couverts, 639 récents |
| Conflits | 30 ouverts : 8 de score, 22 d'horaire ; **aucun score écrasé ou inventé** |
| Joueurs | 8 020 statistiques ; couverture réelle limitée à l'Angleterre ; classement mesuré ajouté |
| Cotes | 1 390 snapshots / 15 rencontres ; mouvement et CLV ajoutés, mais **une seule observation par book** |
| Tests | **542 tests passés** (533 de référence + 9 V4) |
| Infrastructure | Toujours locale/WSL ; architecture hébergée documentée, non déployée |

Le statut global reste **« consolidation mesurée, rentabilité non démontrée »**.
Les ajouts 4.0 rendent les limites visibles ; ils ne créent pas de supériorité
statistique.

## 2. Correctifs livrés

### 2.1 Sensibilité Everton : cause exacte de l'écart 4,89 / 7,40

L'ancien fichier `value_audit_everton_liverpool.json` avait été produit sans
heure de référence figée. Il avait utilisé `model_probability = 26,1043 %`,
puis appliqué −3 points, soit **23,1043 %** :

```text
23,1043 % × 4,54 − 1 = 4,8935 %
```

La base auditée est **26,6574 %**. La ligne correcte est donc :

```text
(26,6574 % − 3 pt) × 4,54 − 1
= 23,6574 % × 4,54 − 1
= 7,4046 %
```

Le script `matchiq_v3_value_audit.py` accepte maintenant `--as-of` et fige
l'heure dans le rapport. Le rapport a été régénéré avec
`--as-of 2026-11-29T07:45:00+00:00` : `model_probability = 0,266574`,
`expected_value_per_unit = 0,250232`, et la sensibilité à −3 pt / 4,54 vaut
**0,074046**. Le rapport dédié est
`reports/matchiq_v4/sensitivity_everton.json`.

Ce n'était donc pas une erreur de formule EV : c'était une **référence
incohérente entre deux rapports**. La correction ne change ni la cote, ni la
marge, ni le verdict ; elle rend le chiffre attribuable.

### 2.2 Cache des décisions

Le calcul des 8 prochaines décisions construit le contexte de chaque match et
coûtait environ 24 secondes à froid. Le nouvel endpoint conserve le résultat
dans `matchiq_decision_cache` avec une date d'expiration :

- calcul complet : **24,301 s** (mesure du préchauffage) ;
- lecture depuis le cache : **0,025 s** sur la même base ;
- TTL de l'endpoint : 300 s par défaut, `refresh=true` pour recalculer ;
- le cache expose `computed_at`, `expires_at`, `duration_ms` et `hit` ;
- il ne fabrique aucune probabilité : il restitue un calcul horodaté.

Le script `scripts/matchiq_v4_warm_cache.py` permet de préchauffer le cache
après une collecte. Un cache plus ancien que son TTL n'est jamais servi.

### 2.3 Résultats et classements

Le plan de résultats existant a été appliqué après sauvegarde de la base :

| Indicateur | Valeur |
|---|---:|
| Résultats confirmés | 1 238 |
| Scores mis à jour | **37** |
| Déjà présents dans l'historique | 1 259 |
| Rencontres encore sans score après application | 1 876 |
| Rapport | `automation-results-20261129T101532Z.json` |

Les classements officiels ont été récupérés séparément :

| Compétition | Lignes | Leader | Points |
|---|---:|---|---:|
| Premier League | 20 | Arsenal | 28 |
| Serie A | 20 | Lazio | 35 |
| La Liga | 20 | Barcelone | 36 |
| Bundesliga | 18 | Dortmund | 24 |
| Ligue 1 | 18 | PSG | 29 |

Ces classements sont des instantanés du 29/11, pas une validation du modèle.

### 2.4 Réconciliation : ce qui est réellement réparable

Le bilan parlait de 1 673 trous. Après application des 37 résultats, l'audit
`scripts/matchiq_v4_reconcile.py` en classe **1 674** :

| Catégorie | Volume | Interprétation |
|---|---:|---|
| Hors couverture historique | 466 | Compétition absente des sources historiques ; aucun score local à relier |
| Trous anciens dans une compétition couverte | 569 | Source existante mais résultat non retrouvé |
| Trous récents | 639 | Résultat pas encore disponible ou non collecté |
| **Total** | **1 674** | Aucun score inventé |

Les doublons ne sont pas tous des erreurs : 164 groupes, dont **51 identiques**,
**52 partiels**, **55 sans score** et **6 réellement contradictoires**. Les
observations multi-sources identiques sont conservées ; les 6 désaccords et les
8 conflits de score restent ouverts. Les 22 conflits d'horaire restent également
ouverts lorsqu'aucune preuve de fuseau/canonicalisation ne tranche.

Le script est un audit : il n'écrit aucun score. Le seul écrit de cette passe
est le plan de résultats déjà validé par la tâche d'automatisation.

## 3. Nouveaux modules et routes 4.0

| Module | Rôle | Route |
|---|---|---|
| `v4.decisions` | calcul + cache persistant | `GET /api/v3/decisions/upcoming` (cache) |
| `v4.health` | santé, fraîcheur, alertes | `GET /api/v4/health` |
| `v4.odds_movement` | ouverture/current/closing, mouvement, CLV | `GET /api/v4/odds/movement/{match_id}`, `GET /api/v4/odds/clv` |
| `v4.risk` | Kelly plafonné, exposition, drawdown | `GET /api/v4/risk/stake`, `POST /api/v4/risk/portfolio`, `GET /api/v4/risk/drawdown` |
| `v4.model_performance` | Brier, log-loss, accuracy par modèle/marché | `GET /api/v4/model/performance` |
| `v4.router` | classement joueurs mesuré | `GET /api/v4/players/rankings` |
| `v4.router` | historique versionné et impact du XI | `GET /api/v4/matches/{id}/analysis-history`, `/player-impact` |

Le module de mouvement distingue explicitement `opening`, `intermediate`,
`current` et `closing`. Une clôture n'est exposée que si son snapshot précède
réellement le coup d'envoi ; dans le cas contraire, `closing_source` vaut
`not_available`. Le CLV n'est donc pas calculé à partir d'un prix live.

La gestion de risque ne place jamais de pari : toutes les réponses portent
`execution: "manual_only"`. Le plafond par défaut est de 2 % de bankroll par
sélection et 10 % au total ; ces paramètres sont des garde-fous, pas une
recommandation de mise.

## 4. Données : ce qui reste réellement limité

### 4.1 Joueurs

Les 8 020 lignes sont liées, mais la couverture sportive reste très déséquilibrée :

| Compétition | Lignes | Joueurs distincts |
|---|---:|---:|
| Premier League | 7 910 | 674 |
| Championship | 40 | 40 |
| League Two | 70 | 70 |

Les 110 lignes hors Premier League proviennent d'une seule journée. Il n'y a
donc **pas** de couverture multi-compétitions exploitable pour Ligue 1, Liga,
Serie A, Bundesliga ou coupes européennes. Aucun profil n'a été dupliqué ou
inventé pour masquer ce trou. Le classement joueurs expose les minutes, la
fiabilité et un avertissement d'échantillon ; il ne crée pas de note éditoriale.

### 4.2 Compositions

`lineups = 0`. La tentative d'actualisation a été refusée par le plafond local
API-Football :

```text
ApiFootballError: Plafond local API-Football atteint
(20 requêtes/jour, calendrier et détails cumulés).
```

Le rapport d'échec est conservé dans
`reports/matchiq_v3_recovery/automation-availability-20261129T101629Z.json`.
La fusion continue donc avec des XI probables. Aucune composition officielle
n'est affichée comme confirmée.

### 4.3 Cotes et CLV

1 390 snapshots, 15 rencontres, 9 bookmakers. Sur Everton, chaque book n'a
qu'une observation : le mouvement est donc `stable` et aucune clôture n'est
prouvée. Le module est fonctionnel et testé, mais le CLV réel reste
**non mesurable** avec cette couverture. Il faudra plusieurs captures avant le
coup d'envoi, puis une capture de clôture.

### 4.4 Prédictions live

14 502 résultats de prédictions réglées sont des backtests ; **0 prédiction
live réglée**. La calibration live et le rendement réel ne sont donc pas
mesurables. Le health check le signale explicitement.

## 5. Feuille de route : état après cette passe

| Priorité | État | Action réalisée / blocage |
|---|---|---|
| P0 Stabilisation | **Renforcée** | 542 tests, intégrité, cache, health check |
| P1 Données sportives | **Partielle** | 37 résultats appliqués ; 1 674 trous classés ; couverture joueurs toujours étroite |
| P2 Effectifs | **Bloquée** | 0 composition ; plafond API-Football atteint |
| P3 Cotes | **Partielle** | 1 390 snapshots ; mouvement/CLV codés ; pas de clôture réelle |
| P4 Intelligence unifiée | **Non démontrée** | fusion toujours non supérieure au collectif ; aucun nouveau backtest après les 40 profils |
| P5 Moteur prédictif | **Partielle** | calibration 2 marchés sur 6 ; pas de nouvelle validation |
| P6 Décisions financières | **Outillée, non validée** | risque/CLV disponibles ; 0 prédiction live réglée |
| P7 Interface | **Partielle** | API décisions rapide ; interface non re-testée visuellement dans cette passe |
| P8 Infrastructure | **Non réalisée** | dépendance WSL ; aucune souscription/déploiement |
| P9 Validation finale | **Non atteinte** | échantillon live et couverture insuffisants |

## 6. Critères de réception

| Domaine | Critère | État |
|---|---|---|
| Historique | Données réconciliées, trous documentés | Partiel : 1 674 classés, 8 conflits de score ouverts |
| Compétitions | Couverture connue et actualisée | Partiel : 5 classements, couverture joueurs étroite |
| Joueurs | Historique individuel exploitable | Non : 674 joueurs PL, 110 lignes hors PL |
| Équipes | Classements fiables | 5 classements officiels récupérés |
| Compositions | Informations confirmées | Non : 0 composition |
| Absences | Impact intégré et mesuré | Partiel : 18 événements, 8 avec effet |
| Fusion | Gain hors échantillon | Non : IC contient zéro |
| Cotes | Plusieurs books et historique horodaté | Partiel : 9 books, 15 rencontres, 1 snapshot/book |
| Prédictions | Calibration par marché | Partiel : 2 marchés validés sur 6 |
| Décisions | EV correctement calculée | Oui pour le cas audité ; sensibilité corrigée |
| Traçabilité | Prédictions immuables et réglées | Versionnement présent ; 0 live réglé |
| Interface | Analyses accessibles | API oui ; parcours navigateur non re-testé |
| Automatisation | Synchronisation permanente | Non : WSL, plafond API |
| Infrastructure | Indépendante du PC | Non : architecture seulement documentée |
| Finance | Rendement documenté | Non : aucun échantillon live réglé |

## 7. Validation exécutée

```text
compileall backend scripts                    → rc 0
pytest backend/tests -q                       → 542 passed, 1 warning
PRAGMA integrity_check                        → ok
PRAGMA foreign_key_check                      → aucune violation
GET /api/v4/health                            → 200
GET /api/v3/decisions/upcoming?limit=8        → 200, cache hit
GET /api/v4/model/performance                 → 200
GET /api/v4/players/rankings                  → 200
```

Les 533 tests de référence sont conservés ; 9 tests V4 couvrent la sensibilité,
le risque, le mouvement des cotes, le CLV, la santé, le cache, la performance
des modèles et l'enregistrement des routes.

## 8. Fichiers de preuve

- `reports/matchiq_v4/sensitivity_everton.json`
- `reports/matchiq_v4/reconciliation.json`
- `reports/matchiq_v4/summary.json`
- `reports/matchiq_v3_recovery/value_audit_everton_liverpool.json` (régénéré avec `reference_as_of`)
- `reports/matchiq_v3_recovery/automation-results-20261129T101532Z.json`
- `reports/matchiq_v3_recovery/automation-standings-20261129T101551Z.json`
- `reports/matchiq_v3_recovery/automation-availability-20261129T101629Z.json`
- `backend/app/v4/`
- `scripts/matchiq_v4_reconcile.py`, `scripts/matchiq_v4_sensitivity.py`, `scripts/matchiq_v4_warm_cache.py`

## 9. Verdict

Cette passe corrige les défauts démontrables : référence de sensibilité,
lenteur de l'endpoint, absence de cache, absence d'alertes de fraîcheur,
absence de mouvement/CLV/risque/performance mesurée, et classification des
trous de données. Elle applique les résultats et classements déjà disponibles.

Elle ne peut pas, sans nouvelles sources ou sans budget d'API, fabriquer des
compositions officielles, étendre les statistiques joueurs à l'Europe, créer
des clôtures de cotes qui n'ont pas été capturées, ou démontrer une rentabilité
live. Ces points restent des blocages explicites, pas des fonctionnalités
simulées.