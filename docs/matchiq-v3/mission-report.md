# MatchIQ 3.0 — Rapport de mission (incrément 1)

Date : 2026-11-28. Base : `backend/matchiq.sqlite3` locale. Aucun déploiement,
aucune base distante, aucun service payant, aucune cote inventée.

> **Mise à jour du 29/11/2026.** Le prompt maître complet (P0 → P10, 17
> livrables) a été reçu après la rédaction de ce rapport. Le périmètre de
> l'incrément 1 reste valable ; les mesures et corrections de la phase P0 sont
> consignées dans `executive-diagnostic.md` et dans la section 7 ci-dessous.
>
> **Périmètre initial.** Ce rapport couvre les **12 capacités explicitement
> énumérées** par le premier prompt, en s'appuyant sur l'état 2.0 déjà vérifié
> (`docs/matchiq-v2/finalization-report.md`).

## 1. Les 12 capacités demandées

| # | Capacité | État | Preuve |
|---|---|---|---|
| 1 | Situation actuelle de chaque compétition | **livré** | `GET /api/v3/competitions/state` : 449 familles, 27 avec ≥ 50 résultats ; saison, volumes 30 j, fraîcheur, classement calculé, matchs à venir |
| 2 | Conserver et exploiter les historiques | déjà 2.0 | 30 556 résultats, 8 046 prédictions de backtest |
| 3 | Évaluer les équipes | déjà 2.0 | `team_intelligence` (log-linéaire, Elo, forme) |
| 4 | Évaluer les joueurs | déjà 2.0 | 674 joueurs FPL, 461 profils `player-v2.1` |
| 5 | Relations joueurs ↔ équipe | déjà 2.0 | `select_xi`, contributions, XI probable vs référence |
| 6 | Compositions et absences | **bloqué par les données** | code présent ; `lineups = 0`, `availability_events = 0` |
| 7 | Probabilités justifiées | déjà 2.0 | Dixon-Coles + Poisson, modes explicites |
| 8 | Comparer aux cotes | **livré** | retrait de marge 1N2, `edge`, cotes lues dans `matchiq_manual_odds` / `matchiq_odds_cache` |
| 9 | Valeur espérée positive | **livré, gaté** | `EV = p × cote − 1`, seuil +3 %, `value_candidate` seulement si marché validé |
| 10 | Matchs et marchés à éviter | **livré** | verdicts `avoid` / `no_odds` / `no_bet` + raisons par marché |
| 11 | Mesurer chaque prédiction | **livré** | `settle_backtest` règle 8 046 prédictions historiques ; journal live déjà réglable |
| 12 | Améliorer progressivement | **livré, mesuré** | calibration Platt hors échantillon, registre `calibration_models` |

## 2. Calibration : ce que les données disent vraiment

Protocole : 1 341 prédictions de backtest par marché, triées par coup d'envoi,
60 % entraînement / 40 % évaluation (537 matchs postérieurs). Aucune
transformation n'est retenue si elle ne gagne pas au moins 0,002 de Brier **et**
ne réduit pas le log loss.

| Marché | Brier brut | Brier taux de base | ECE | Platt | Statut |
|---|---|---|---|---|---|
| `home_win` | **0,2196** | 0,2456 | 0,0218 | 0,2196 | **validé (identity)** |
| `away_win` | **0,1961** | 0,2190 | 0,0350 | 0,1962 | **validé (identity)** |
| `draw` | 0,1827 | 0,1835 | 0,0171 | 0,1827 | rejeté (non informatif) |
| `over_1_5` | 0,1711 | 0,1694 | 0,0368 | 0,1693 | rejeté (non informatif) |
| `over_2_5` | 0,2437 | 0,2474 | 0,0329 | 0,2435 | rejeté (gain 0,0036 < 0,005) |
| `btts_yes` | 0,2429 | 0,2470 | 0,0331 | 0,2451 | rejeté (Platt dégrade) |

Lecture honnête :

- les probabilités 1N2 domicile/extérieur sont **déjà calibrées** (ECE ≤ 0,035)
  et battent le taux de base de 2,3 à 2,6 points de Brier : elles sont jugées
  utilisables, sans transformation ;
- le nul, Over 1,5, Over 2,5 et BTTS **ne battent pas** le taux de base sur cet
  échantillon : aucune valeur n'y sera déclarée ;
- Platt n'améliore rien ici (les gains sont ≤ 0,0017) : la transformation est
  rejetée et l'échec est conservé en base, pas masqué.

Conséquence directe : `value_candidate` n'est possible que sur `home_win` et
`away_win`, et seulement avec une cote réelle fraîche. Aujourd'hui, aucune cote
future n'existe en base, donc toutes les rencontres sortent en `no_odds`.

## 3. Vérifications exécutées

| Vérification | Résultat |
|---|---|
| Tests complets | **504 réussis, 0 échec** (14,3 s), dont 22 nouveaux tests 3.0 |
| `GET /api/v3/competitions/state` | 200 — 449 familles, 27 retenues, classements calculés |
| `GET /api/v3/decision/{match}` | 200 — 48 marchés, verdict `no_odds`, 0 cote |
| `GET /api/v3/decisions/upcoming?limit=3` | 200 — 3 évalués, 6 écartés faute d'historique, 11,9 s |
| `GET /api/v3/calibration` | 200 — 2 marchés validés, 4 rejetés, 1 341 échantillons/marché |
| `POST /api/v3/calibration/run` | 200 — idempotent, n'écrit rien sans échantillon suffisant |
| Règlement backtest | **8 046 prédictions** réglées depuis `historical_matches`, 0 conflit |

Détail des verdicts observés :

```
Çorum FK – Kocaelispor     → avoid    (insufficient_data, cotes absentes)
ADO Den Haag – FC Utrecht  → no_odds  (collective_only)
Udinese – Fiorentina       → no_odds  (collective_only)
Everton – Liverpool        → no_odds  (individual_collective, 0 cote)
```

## 4. Limites assumées

1. **Aucune cote future en base.** Neuf instantanés 1N2 existent (API-Football,
   29/10/2026) et concernent des matchs joués. Sans saisie manuelle ou
   rafraîchissement de cotes, la plateforme ne peut pas conclure à une valeur :
   c'est un manque de données, pas un choix de conception.
2. **Marchés autres que 1N2 non comparables** : aucune cote Over/Under, BTTS ou
   handicap n'est stockée.
3. **Draw, Over 1,5, Over 2,5, BTTS non validés** : la plateforme les affiche
   mais refuse d'y voir une valeur.
4. **Calibration sur backtest uniquement** : 0 prédiction live réglée à ce jour
   (2 matchs en attente, 29/11/2026).
5. **Compositions et absences toujours absentes** : la capacité 6 reste bloquée.
6. **État des compétitions** : les familles anglaises apparaissent parfois sous
   deux libellés (« england league one » / « angleterre league two ») car les
   sources mélangent les noms anglais et français ; le classement est calculé,
   pas officiel.
7. **`decisions/upcoming` coûte ~4 s par match** (réestimation des forces) : la
   route est volontairement limitée à 25 matchs.
8. **Aucune interface 3.0** : la couche est exposée par API ; la page
   « Intelligence unifiée » 2.0 n'affiche pas encore ces verdicts.

## 5. Suite recommandée

1. Alimenter les cotes : saisie manuelle Winamax (déjà modélisée) ou
   rafraîchissement API-Football, avec horodatage systématique.
2. Étendre la calibration aux marchés asiatiques quand des cotes existeront.
3. Ajouter les compositions probables dès qu'une source légale est disponible
   (capacité 6).
4. Exposer les verdicts dans l'interface, avec la distinction
   `value` / `watch` / `no_odds` / `avoid` déjà produite par l'API.
5. Fournir la suite du prompt maître (priorités P1…Pn, conditions de fin) pour
   cadrer l'incrément suivant.

## 6. Fichiers

**Ajoutés** : `backend/app/v3/{__init__,model_inputs,decision,learning,competition_state,db_utils}.py`,
`scripts/matchiq_v3_calibrate.py`,
`backend/tests/test_matchiq_v3_decision.py`,
`docs/matchiq-v3/{README,decision-engine,mission-report}.md`.

**Modifiés** : `backend/app/main.py` (5 routes 3.0),
`backend/app/v2/journal.py` (`settle_backtest`).

## 7. Correctif P0 (29/11/2026)

L'inventaire mesuré sur la base réelle corrige deux affirmations de ce rapport
et du rapport 2.0, et en confirme une troisième :

| Affirmation initiale | Mesure P0 | Correction |
|---|---|---|
| « 4 027 lignes de statistiques rattachées à une rencontre » | 4 027 lignes portent une `fixture_key` ; **1 402 (17,5 %)** sont liées par identité exacte, **1 611 (20,1 %)** par date + équipe | le chiffre de 4 027 était un nombre de clés, pas de liaisons |
| « 674 joueurs avec xG » | **7 910** lignes `expected_goals` / `expected_assists`, **674** joueurs, 342,96 xG cumulés | **confirmé** ; l'inventaire initial cherchait les clés `xg`/`xa`, pas `expected_*` |
| « résultats à jour » après le refresh | dernier résultat au **2026-11-01**, 27 jours de retard ; **2 873** fixtures passées sans score | le job `results` ne fait qu'une consolidation locale |

Autres mesures :

- **204** identifiants historiques NULL réparés (0 restant, 0 doublon) ;
- **18** prédictions live, **0** réglée ;
- **9** instantanés de cotes, **0** sur un match futur ;
- **505** tests réussis, 0 échec ;
- **55** groupes de doublons d'identité, **29** entités en file de résolution.

Détail complet : `executive-diagnostic.md`, `historical-data-quality.md`,
`current-data-freshness.md`, `regression-tests.md`.
