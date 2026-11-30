# MatchIQ 3.1 — état du programme

Dernière mise à jour : 2026-11-29. Base locale : `backend/matchiq.sqlite3`.
Aucun déploiement, aucune base distante, aucune mise financière, aucun commit.

La phase **P0 3.0** reste la base documentaire. La mission **3.1** a remis les
données en état : résultats, calendrier, identités, liaisons joueurs,
classements, cotes, décisions et backtest.

## 1. Chiffres clés après 3.1

| Indicateur | Valeur |
|---|---:|
| Résultats historiques | **31 802** (30 556 avant) |
| Scores importés dans `matches` | **974** |
| Scores confirmés sans écrasement | **75** |
| Fixtures futures | **1 140** au 29/11 06:10 UTC, jusqu'au **28/12/2026** |
| Fixtures passées sans score | **1 901** (2 873 avant) |
| Groupes d'identité | **55** : 50 doublons exacts, 5 conflits isolés |
| Liaisons joueurs confirmées | **1 402** / 8 020 (17,48 %) |
| Liaisons probables | **621** (7,74 %) |
| Classements officiels | **5** ligues (PL, SA, PD, BL1, FL1) |
| Snapshots de cotes | **135** sur **5** rencontres |
| Prédictions live | **18** sur 3 matchs, **0** réglée (matchs futurs) |
| Tests | **511 passed**, 1 warning |
| Intégrité SQLite | `ok`, clés étrangères propres |

## 2. Documents 3.1

| Document | Contenu |
|---|---|
| `historical-results-recovery.md` | sources, 2 535 résultats, 974 imports, 1 246 historiques |
| `fixture-reconciliation.md` | plan, conflits, catégories des 2 873 fixtures |
| `team-identity-resolution.md` | 55 groupes, 5 conflits, file d'entités |
| `player-match-linkage.md` | 1 402 confirmées, 621 probables, 5 997 non résolues |
| `current-calendar.md` | 1 142 fixtures, 29/11 → 28/12, sources |
| `current-standings.md` | classements officiels et limites de cohérence |
| `live-prediction-settlement.md` | les 18 prédictions, marché par marché |
| `odds-collection-status.md` | 135 snapshots, 5 rencontres, quotas |
| `decision-engine-validation.md` | marchés validés/rejetés, verdicts du 29/11 |
| `updated-backtest.md` | backtest chronologique et calibration 3.1 |
| `automation-status.md` | lanceur verrouillé, fréquences, rapport |
| `remaining-blockers.md` | blocages mesurés et conditions de fin |

## 3. Documents P0 conservés

`executive-diagnostic.md`, `historical-data-quality.md`,
`current-data-freshness.md`, `provider-coverage.md`,
`keep-improve-remove-add.md`, `automation-and-refresh.md`,
`regression-tests.md`, `remaining-limitations.md`, `decision-engine.md`,
`mission-report.md`.

## 4. Règles tenues

- Aucune donnée inventée : un champ absent reste absent.
- Aucun score historique écrasé : les divergences vont en file de conflit.
- Aucune correspondance par simple ressemblance : identité normalisée unique
  ou identifiant fournisseur.
- Aucune ancienne prédiction recalculée.
- Aucune cote historique reconstituée.
- Aucune mise financière.

## 5. Commandes

```bash
# tests
.venv/bin/python -m pytest backend/tests -q -p no:cacheprovider

# résultats (fetch puis plan/apply)
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --fetch
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --apply

# identités et liaisons
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_identity --queue
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --links

# calendrier, classements, cotes
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task fixtures --apply
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task standings --apply
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task odds --apply

# backtest et calibration
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_backtest --days 365
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_calibrate --source backtest --settle
```

## 6. Limites majeures

- 1 673 fixtures sans résultat gratuit.
- 181 doublons de fixtures, 5 conflits de score non arbitrés.
- 15 entrées d'identité ouvertes.
- 5 997 statistiques joueurs non résolues.
- Classements internes non recalculés : base 2026/27 incomplète.
- Cotes collectées sur 5 rencontres seulement, marché 1N2.
- Aucun ordonnanceur système installé.
