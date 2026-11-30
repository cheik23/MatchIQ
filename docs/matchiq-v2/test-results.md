# MatchIQ 2.0 — Résultats des tests

> **Mise à jour du 28/11/2026.** État final : **481 réussis, 0 échec** (13,7 s).
> Les 2 échecs décrits plus bas sont corrigés sans toucher à la logique métier
> (fixtures à coup d'envoi futur calculé). Nouveaux fichiers :
> `test_matchiq_v2_live_journal.py` (3 tests) et `test_matchiq_v2_refresh.py`
> (5 tests). Détail complet dans `finalization-report.md` §6.
>
Environnement : WSL Ubuntu, `~/MatchIQ/.venv` (Python 3.11.9, pytest 8.3.5).
Toutes les commandes ci-dessous ont été **réellement exécutées** le 2026-11-28.

## 1. Environnement réparé (historique)

L'audit précédent signalait `.venv/bin/python` inaccessible. Diagnostic : le
binaire existe et fonctionne depuis WSL ; l'échec venait de l'appel depuis
Windows/Git Bash (mauvais interpréteur). Aucune dépendance n'a été modifiée.

```
wsl.exe -e bash -lc 'cd ~/MatchIQ && .venv/bin/python -c "import sys, pytest; print(sys.version, pytest.__version__)"'
```

## 2. Suite complète

```
wsl.exe -e bash -lc 'cd ~/MatchIQ && .venv/bin/python -m pytest backend/tests -q -p no:cacheprovider'
```

Résultat : **471 passed, 2 failed, 1 warning in 14,98 s**.

| Moment | Réussis | Échoués |
|---|---|---|
| Avant travaux (référence) | 442 | 2 |
| Après travaux | **471** | 2 (les mêmes) |

Aucune régression : +29 tests ajoutés, tous verts.

### Les 2 échecs restants (préexistants)

`backend/tests/test_matchiq_virtual_betting.py` :

- `test_manual_1x2_comparison_is_exploratory_not_authorized`
- `test_non_1x2_market_is_never_given_an_invented_probability`

Cause : leurs fixtures fixent un coup d'envoi au **2026-11-10**, désormais
passé. Le code refuse maintenant la capture (`capture_after_kickoff`) alors que
le test attendait `market_not_comparable`. Ces deux tests échouaient **déjà
avant** les travaux, pour la même raison de date. Ils n'ont pas été désactivés
ni affaiblis : la correction correcte consiste à dater leurs fixtures dans le
futur, ce qui touche un module (paris virtuels) hors périmètre de cette mission.

## 3. Tests MatchIQ 2.0 ajoutés

`backend/tests/test_matchiq_v2_foundations.py` — **29 tests**, 0,51 s :

```
.venv/bin/python -m pytest backend/tests/test_matchiq_v2_foundations.py -q
# 29 passed
```

| Domaine | Tests |
|---|---|
| Identités d'équipes | variantes documentées (Bayer 04/Bayer, Bologna/1909, Udinese/Calcio), non-fusion (Manchester City/United, Deportivo/Alaves, Bristol), consolidation de famille, portée par compétition, refus des alias globaux ambigus, refus de similarité seule |
| Backfill | conservation des 3 lignes historiques, création d'une équipe unique pour Paris SG / Paris Saint-Germain FC, fixtures ≥ 2 |
| Joueurs | mapping des postes, `parse_stats` sans invention, exclusion des 0 minute, fiabilité faible sur 450 min, contribution `None` sans stats |
| Forces | récupération de l'équipe la plus forte, Elo ordonné, forme bornée ±0,10 |
| Anti-fuite | `load_results` ne retourne que 9 des 25 rencontres avant la date |
| Buts/marchés | grille normalisée, 1N2 = 1, over 0,5 > 1,5 > 2,5 > 3,5, libellés exacts (`Plus de 0.5 buts` ≠ 2,5), règles de règlement, ρ borné |
| Fusion | Δ = 0 à composition habituelle, baisse si titulaire `out`, absence postérieure ignorée, repli `collective_only` sans stats, abstention si identité non résolue |
| Journal | écriture unique, règlement idempotent, Brier/log loss calculés, versionnage conservé, clé de match stable entre sources |

## 4. Backtest reproductible (smoke puis complet)

```
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_backtest \
  --db backend/matchiq.sqlite3 --days 365 --limit 300 \
  --families "england premier league,spain la liga,italy serie a,germany bundesliga,france ligue 1"
```

Résultat (300 matchs candidats, 5 grands championnats) : 278 évalués,
21 abstentions `insufficient_history`, 1 `identity_unresolved`.
Accuracy 49,64 % vs référence naïve 43,17 % ; Brier 0,6003 vs 0,6482 ;
log loss 1,0032 vs 1,0711. Fusion ≡ collectif (aucune donnée joueur).

Le backtest complet et son détail figurent dans `backtest-report.md`.

## 5. Ce qui n'a pas été testé

- Aucun test end-to-end navigateur : le correctif frontend
  (`matchiq-best-choices.js`) est vérifié par lecture et par les libellés
  serveur testés, mais **pas** par exécution dans un navigateur.
- Aucun test de charge ni de latence de l'API 2.0.
- Aucun test avec une base PostgreSQL : `database/schema.sql` reste une
  référence conceptuelle, jamais appliquée.
- Le flux de collecte fournisseur (API-Football/StatsBomb) n'est pas testé :
  il n'est pas implémenté (voir `remaining-limitations.md`).
