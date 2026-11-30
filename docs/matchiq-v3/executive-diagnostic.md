# MatchIQ 3.0 — diagnostic exécutif (P0)

Date : 2026-11-29. Base : `backend/matchiq.sqlite3` (88 236 032 octets).
Périmètre : diagnostic et conservation, sans reconstruction des couches 2.0/3.0
déjà livrées. Aucun déploiement, aucune base distante, aucun service payant.

**Source unique des chiffres** : `scripts/matchiq_v3_inventory.py`, exécuté sur
la base réelle ; sorties dans `reports/matchiq_v3_p0/inventory.json` et
`inventory.md`. Chaque valeur est une requête SQL, pas une estimation.

**Sauvegarde vérifiée avant réparation** :
`.matchiq-backups/pre-v3-p0-20261129T050948Z.sqlite3` — `PRAGMA integrity_check`
= `ok`, 30 556 résultats, 8 064 prédictions au moment de la copie.

## 1. Résumé exécutif

| # | Constat mesuré | Conséquence |
|---|---|---|
| 1 | **30 556 résultats** de 2014-07-19 à **2026-11-01**, 10 saisons, 449 familles, 500 libellés, 4 175 équipes canoniques | l'historique est réel et volumineux, mais il s'arrête il y a **27 jours** |
| 2 | **2 873 fixtures passées sans score** dans `matches` ; **153 matchs futurs seulement**, tous avant le **30/11/2026** | le calendrier et les résultats courants ne sont pas à jour ; impossible de régler le journal live |
| 3 | **782 joueurs** ont des statistiques, **8 020 lignes**, mais **1 402 seulement (17,5 %)** sont rattachées à un résultat historique | la fusion joueurs/équipes ne peut couvrir qu'une petite partie du backtest |
| 4 | **7 910 lignes xG/xA** (`expected_goals`, `expected_assists`) pour **674 joueurs** ; aucun champ littéral `xg`/`xa` | l'affirmation 2.0 « 674 joueurs avec xG » est **confirmée** ; l'inventaire initial l'avait manquée car les champs sont nommés `expected_*` et sérialisés en texte |
| 5 | **204 identifiants historiques NULL** trouvés, puis **204 réparés** (0 restant), sans doublon | défaut d'intégrité introduit par le refresh 2.0 ; corrigé de façon additive |
| 6 | **9 instantanés de cotes**, dont 7 exploitables, tous du **27–29/10/2026** ; **0 cote sur un match futur** | aucune valeur espérée vérifiable aujourd'hui : toutes les décisions sortent en `no_odds` |
| 7 | **0 composition**, **0 absence**, **0 classement officiel** stockés | les capacités 6 (compositions/absences) et une partie de l'intelligence d'équipe restent bloquées par les données |
| 8 | **18 prédictions live, 0 réglée** ; 8 046 prédictions de backtest, toutes réglées ; 6 modèles de calibration, 2 validés | la mesure live n'a encore produit aucun résultat réel |
| 9 | **55 groupes de doublons d'identité** (55 lignes excédentaires, 5 avec scores divergents), **12 conflits** de match, **29 entités** en file de résolution | qualité d'identité perfectible, sans perte de données |
| 10 | **505 tests réussis, 0 échec** (14,35 s) | aucune régression après la réparation des identifiants |

## 2. Inventaire des données

| Objet | Valeur mesurée |
|---|---:|
| Résultats historiques | 30 556 |
| Saisons distinctes | 10 |
| Familles de compétitions | 449 |
| Libellés de compétitions | 500 |
| Équipes canoniques (famille + nom) | 4 175 |
| Rencontres dans `matches` | 3 443 |
| Rencontres `matches` avec score | 417 |
| Rencontres `matches` sans score | 3 026 |
| · dont futures | 153 |
| · dont passées | 2 873 |
| Joueurs (profils) | 2 770 |
| Joueurs avec statistiques | 782 |
| Lignes de statistiques individuelles | 8 020 |
| Lignes rattachées à un résultat historique | 1 402 |
| Joueurs avec minutes > 0 | 461 |
| Profils persistés (`player_ratings`) | 461 joueurs / 922 lignes |
| Compositions (`lineups`) | 0 |
| Absences (`availability_events`) | 0 |
| Cotes manuelles | 0 |
| Instantanés de cotes | 9 (7 exploitables) |
| Prédictions live | 18 |
| Prédictions de backtest | 8 046 |
| Prédictions live réglées | 0 |
| Modèles de calibration | 6 (2 validés) |

### 2.1 Répartition des résultats par saison

| Saison | Résultats |
|---|---:|
| 2014/15 | 180 |
| 2018/19 | 2 011 |
| 2019/20 | 1 272 |
| 2020/21 | 2 325 |
| 2021/22 | 612 |
| 2022/23 | 2 886 |
| 2023/24 | 6 209 |
| 2024/25 | 8 474 |
| 2025/26 | 4 345 |
| 2026/27 | 2 242 |

La profondeur est inégale : 2015/16 et 2016/17 sont absentes, 2021/22 est
faible. Toute comparaison de modèles doit donc être stratifiée par saison, pas
seulement globale.

### 2.2 Provenance des résultats

| Source | Résultats |
|---|---:|
| openfootball | 15 886 |
| openfootball-europe | 10 366 |
| openligadb | 1 972 |
| api_football | 1 714 |
| football-data.org | 224 |
| football-data.co.uk | 190 |
| consolidated:espn | 173 |
| consolidated:api_football | 19 |
| consolidated:openligadb | 12 |

Les libellés `consolidated:*` correspondent aux 204 lignes ajoutées par le
refresh 2.0 ; leurs identifiants ont été réparés le 29/11/2026.

## 3. Couverture des compétitions cibles

| Compétition | Résultats | Saison 2026/27 | Dernier résultat | Statut mesuré |
|---|---:|---:|---|---|
| Premier League (Angleterre) | 1 554 | 34 | 2026-11-01 | couverte |
| Championship (Angleterre) | 48 | 48 | 2026-10-31 | insuffisante |
| Ligue 1 (France) | 1 479 | 30 | 2026-11-01 | couverte |
| Ligue 2 (France) | 426 | 4 | 2026-10-31 | couverte (saison en cours très partielle) |
| La Liga (Espagne) | 1 544 | 34 | 2026-11-01 | couverte |
| Segunda División (Espagne) | 592 | 8 | 2026-11-01 | couverte (saison en cours partielle) |
| Serie A (Italie) | 1 552 | 42 | 2026-11-01 | couverte |
| Serie B (Italie) | 709 | 13 | 2026-11-01 | couverte |
| Bundesliga (Allemagne) | 1 253 | 29 | 2026-11-01 | couverte |
| 2. Bundesliga (Allemagne) | 1 024 | 7 | 2026-11-01 | couverte |
| Eredivisie (Pays-Bas) | 2 400 | 27 | 2026-11-01 | couverte |
| Primeira Liga (Portugal) | 2 462 | 14 | 2026-11-01 | couverte |
| Premiership (Écosse) | 1 104 | 10 | 2026-11-01 | couverte |
| UEFA Champions League | 36 | 36 | 2026-10-21 | insuffisante |
| UEFA Europa League | 0 | 0 | — | absente |
| UEFA Conference League | 0 | 0 | — | absente |

« Couverte » signifie : au moins 50 résultats historiques **et** au moins un
résultat de la saison en cours. Cela ne signifie pas que la saison en cours est
complète : au 29/11, les cinq grands championnats n'ont que 29 à 42 résultats
2026/27 enregistrés, alors que plusieurs journées de novembre manquent.

Les compétitions européennes sont les plus mal couvertes : la Champions League
n'a que 36 résultats (phase de ligue d'octobre), et les tableaux Europa /
Conference sont absents de l'historique bien que 36 fixtures non renseignées
existent dans `matches` pour chacune.

## 4. Fraîcheur réelle

| Donnée | Dernière mise à jour | Âge au 29/11/2026 | Verdict |
|---|---|---|---|
| Résultats (`historical_matches`) | 2026-11-01 20:00 UTC | **27 jours** | périmé |
| Calendrier (`matches.updated_at`) | 2026-11-01 22:57 UTC | **654 h** | périmé |
| Statistiques joueurs (FPL) | 2026-11-28 22:29 UTC | 6,7 h | frais |
| Profils joueurs | 2026-11-28 22:54 UTC | 6,3 h | frais |
| Cotes | 2026-10-29 14:22 UTC | **734,8 h (~30,6 j)** | périmé |
| Compositions | — | jamais | absent |
| Absences | — | jamais | absent |
| Classements officiels | — | jamais | absent |

Le système ne peut donc revendiquer **aucune** donnée « en temps réel ». Les
seules données fraîches sont les statistiques FPL et les profils qui en
dérivent ; elles concernent la Premier League et une partie de la Championship
et de la League Two.

## 5. Intégrité et corrections

### 5.1 Identifiants historiques

`historical_matches.id` est déclaré `TEXT PRIMARY KEY`. SQLite autorise NULL
dans une clé primaire TEXT non déclarée `NOT NULL`. Le job `results` insérait
sans identifiant : **204 lignes** avaient `id = NULL`.

Réparation appliquée le 29/11/2026 :

- identifiant déterministe `consolidated:<sha1>` calculé sur
  (compétition, jour, équipe domicile, équipe extérieure) ;
- reprise des 204 lignes, **0 restante**, **0 doublon d'identifiant** ;
- `PRAGMA integrity_check` = `ok` ;
- aucune ligne, aucun score, aucune provenance modifié ;
- test de non-régression ajouté (`test_legacy_null_ids_are_repaired_without_duplication`).

### 5.2 Doublons et conflits

| Contrôle | Résultat |
|---|---:|
| Groupes d'identité en doublon (famille + équipes + jour) | 55 |
| Lignes excédentaires | 55 |
| Groupes avec scores divergents | 5 |
| Conflits de match (`matchiq_match_conflicts`) | 12 |
| Entités en file de résolution | 29 (18 équipes de membership, 11 équipes manquantes/identiques) |
| Lignes futures dans l'historique | 0 |
| Équipes identiques domicile/extérieur | 0 |
| Scores négatifs | 0 |
| Compétitions vides | 0 |

Les 55 doublons ne sont pas supprimés : ils sont documentés et laissés en place.
La déduplication destructive n'est pas autorisée par la mission.

### 5.3 Liaison des statistiques joueurs

| Mesure | Valeur |
|---|---:|
| Lignes de statistiques | 8 020 |
| Lignes portant une `fixture_key` | 4 027 |
| Rencontres distinctes représentées | 60 |
| Rencontres retrouvées dans l'historique | 21 |
| **Lignes liées par identité exacte** | **1 402 (17,5 %)** |
| Lignes liées par date + équipe (mesure permissive) | 1 611 (20,1 %) |
| Joueurs concernés (identité exacte / date + équipe) | 669 / 714 |

Le rapport 2.0 annonçait « 4 027 lignes rattachées à une rencontre de la base ».
C'était le nombre de lignes portant une clé, pas le nombre de lignes liées. Deux
mesures indépendantes donnent **1 402** (identité exacte de compétition, équipes
et jour) et **1 611** (même jour et même équipe, sans dépendre du libellé de
compétition). Les autres concernent majoritairement des rencontres de novembre
2026 absentes de `historical_matches`.

### 5.4 xG et xA

Le flux FPL ne nomme pas ces champs `xg` / `xa` : il fournit
`expected_goals`, `expected_assists`, `expected_goal_involvements` et
`expected_goals_conceded`, avec des valeurs sérialisées en texte.

| Indicateur | Lignes | Joueurs | Cumul 2026/27 |
|---|---:|---:|---:|
| `expected_goals` | 7 910 | 674 | 342,96 |
| `expected_assists` | 7 910 | 674 | 207,68 |
| `expected_goal_involvements` | 7 910 | 674 | 550,60 |
| `expected_goals_conceded` | 7 910 | 674 | 3 717,88 |

Le rapport 2.0 annonçait « 674 joueurs avec xG » : c'est **exact**. La première
version de cet inventaire avait conclu « 0 xG » parce qu'elle ne cherchait que
les clés `xg`/`xa` et refusait les valeurs texte. La mesure a été corrigée dans
`scripts/matchiq_v3_inventory.py` et dans tous les documents.

`player_intelligence.py` mappe `expected_goals` vers xG et utilise le proxy
buts + passes **seulement** quand la source ne fournit pas de xG/ xA (cas de
KickoffAPI). Les 674 joueurs FPL disposent donc bien de xG par rencontre.

## 6. État réel des phases du prompt maître

| Phase | État | Preuve / limite |
|---|---|---|
| P0 — diagnostic et conservation | **terminé** | ce document, l'inventaire, la sauvegarde, la réparation des 204 ids |
| P1 — référentiels et fiabilité historique | **partiel** | 30 556 résultats, 4 175 équipes, 12 163 alias ; 55 doublons et 29 entités en attente |
| P2 — actualisation présent/passé | **non fait, bloqué identifié** | résultats 27 j, 2 873 fixtures passées sans score, 153 matchs futurs |
| P3 — intelligence des équipes | **existant 2.0, non revalidé en P0** | `v2/team_intelligence.py` ; classements officiels absents |
| P4 — intelligence des joueurs | **existant 2.0, partiel** | 782 joueurs, 1 402 lignes liées, 674 joueurs avec xG FPL |
| P5 — fusion joueurs/équipes | **existant 2.0, non prouvé supérieur** | 20 matchs en mode fusionné, Brier 0,5891 vs 0,5862 en collectif seul |
| P6 — cotes et marchés | **partiel** | couche `v3/decision.py` ; 9 instantanés, 0 cote future |
| P7 — calibration des probabilités | **partiel** | 6 modèles, 2 validés (`home_win`, `away_win`) |
| P8 — décision et risque | **partiel** | verdicts et gate EV ; aucune valeur confirmable sans cote |
| P9 — interface et automatisation | **non fait** | page 2.0 sans verdicts 3.0 ; 3 jobs explicites, aucun ordonnanceur |
| P10 — backtests et validation finale | **non fait pour 3.0** | backtest 2.0 : 1 341 matchs, non rejoué après mise à jour |

## 7. Les 12 critères de réussite, évalués sans complaisance

| Critère | État | Justification mesurée |
|---|---|---|
| 1. Couverture actuelle et historique vérifiable | **partiel** | historique réel ; actualité arrêtée au 01/11 et 2 873 fixtures sans score |
| 2. Traçabilité complète | **partiel** | `data_source` présent ; pas de couple `event_time` / `observed_at` sur l'historique |
| 3. Intelligence individuelle réelle | **partiel** | 782 joueurs, 461 avec minutes, 1 402 lignes liées, xG FPL pour 674 joueurs |
| 4. Intelligence collective | **oui** | forces offensives/défensives, Elo, forme, avantage domicile |
| 5. Fusion mesurable | **partiel** | active sur 20 matchs ; ne bat pas le collectif seul |
| 6. Probabilités calibrées | **partiel** | 2 marchés validés sur backtest, 0 sur live |
| 7. Comparaison sérieuse aux cotes | **non** | 9 instantanés périmés, 0 cote future, pas de clôture |
| 8. Valeur espérée vérifiable | **non** | aucune cote disponible sur un match futur |
| 9. Gestion explicite de l'incertitude | **partiel** | fiabilité et intervalles présents ; pas d'intervalle sur EV |
| 10. Suivi complet des prédictions | **partiel** | 18 live, 0 réglée ; backtest réglé |
| 11. Capacité à ne recommander aucun pari | **oui** | `no_odds`, `no_bet`, `value_unconfirmed` et gate de calibration |
| 12. Absence de données futures dans l'historique | **oui** | 0 ligne historique future ; garde de coup d'envoi sur le journal live |

## 8. Décisions immédiates

1. **Ne pas lancer de backtest 3.0** avant d'avoir actualisé les résultats : les
   2 873 fixtures passées sans score fausseraient toute mesure.
2. **Ne pas afficher de valeur** tant qu'aucune cote future n'existe : le gate
   `value_unconfirmed` doit rester actif.
3. **Actualiser d'abord** résultats et calendrier via les fournisseurs déjà
   branchés (P2), puis rejouer le backtest et la calibration.
4. **Ne pas présenter** les classements calculés comme officiels : aucun
   classement officiel n'est stocké.
5. **Conserver** les 55 doublons documentés jusqu'à une règle de réconciliation
   explicite ; ne pas dédupliquer en masse.

## 9. Reproductibilité

```bash
# sauvegarde (déjà faite) : copie cohérente + integrity_check
# réparation des identifiants (idempotente)
PYTHONPATH=. .venv/bin/python -c "
import sqlite3
from backend.app.v2.refresh import backfill_history_ids
c=sqlite3.connect('backend/matchiq.sqlite3'); c.row_factory=sqlite3.Row
print(backfill_history_ids(c))
"

# inventaire complet
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_inventory

# tests
.venv/bin/python -m pytest backend/tests -q -p no:cacheprovider
```
