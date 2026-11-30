# Évolution de la couverture des cotes — MatchIQ 3.2

## Chiffres

| Mesure | Avant | Après |
|---|---:|---:|
| Snapshots | 135 | **467** |
| Rencontres couvertes | 5 | **5** |
| Bookmakers distincts | 5 | **9** |
| `Match Winner` | 135 | **135** |
| `double_chance` | 0 | **120** |
| `over_under` | 0 | **142** |
| `btts` | 0 | **70** |
| Cache 1N2 (`matchiq_odds_cache`) | 5 | **14 entrées** |

Fenêtre de capture : `2026-11-29T05:46:06Z` → `2026-11-29T05:46:31Z`. Les 467 lignes proviennent de snapshots réels déjà stockés ; le backfill 3.2 n'a effectué **aucun appel réseau**.

## Méthode

1. Lire les `raw_json` des snapshots existants.
2. Extraire les marchés présents : `Match Winner`, double chance, over/under 1,5 et 2,5, BTTS.
3. Conserver le bookmaker, le marché, la ligne, la sélection et l'horodatage d'origine.
4. Insérer avec une clé de déduplication ; ne jamais compléter une cote absente par une cote d'un autre match.

Script : `scripts/matchiq_v3_odds_backfill.py`.

## Politique de fraîcheur

- Cache 1N2 : frais pendant **6 heures** (`CACHE_MAX_AGE_HOURS`).
- Saisie manuelle : **72 heures** (`MANUAL_MAX_AGE_HOURS`), signalée comme telle.
- Au-delà : `stale_odds`, aucune décision de valeur n'est produite.
- L'interface affiche l'âge et la date de capture ; une cote périmée n'est jamais présentée comme actuelle.

## Couverture réelle

La collecte API-Football reste limitée à **5 rencontres** dans les snapshots. Le cache contient 14 entrées, mais toutes ne disposent pas d'un snapshot multi-marchés. Les principales compétitions européennes ne sont donc pas couvertes à grande échelle.

## Everton–Liverpool

Audit reproductible : `scripts/matchiq_v3_value_audit.py` → `reports/matchiq_v3_recovery/value_audit_everton_liverpool.json`.

- 27 snapshots 1N2, 9 bookmakers, tous capturés à `2026-11-29T05:46:12.996873+00:00`.
- Meilleure cote domicile : **Pinnacle 4,69**.
- Marge Pinnacle : **3,30 %** ; probabilité sans marge domicile : **20,64 %**.
- Meilleure cote par issue : Pinnacle (domicile), 1xBet (nul), Betano (extérieur). La marge recalculée sur ce mélange est négative (−0,19 %), ce qui interdit de la traiter comme une marge d'un bookmaker unique.
- Décision : `value_candidate`, probabilité modèle 26,10 %, edge +4,74 pts, EV +22,43 %.
- Sensibilité : avec p −3 pts et cote −0,15, l'EV reste **+4,89 %**. Cela montre la robustesse arithmétique, pas la rentabilité.

## Interdits respectés

- Aucune cote historique inventée.
- Aucune cote d'un match recopiée vers un autre.
- Aucun seuil abaissé pour faire apparaître des sélections.
- Aucune conclusion de rentabilité sans série historique de cotes.
