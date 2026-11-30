# MatchIQ 4.0 — consolidation finale

Document de clôture de la campagne « MISSION MAÎTRE ». Toutes les valeurs citées
proviennent des fichiers de `reports/matchiq_v4/` générés le 2026-11-29, de la base
`backend/matchiq.sqlite3` ou de mesures HTTP réelles sur `127.0.0.1:8013`.
Aucun commit, push, déploiement, appel payant ni pari réel n'a été effectué.

---

## 1. Résumé exécutif

MatchIQ 4.0 est **utilisable localement** pour l'analyse pré-match, le suivi des
probabilités, les décisions expliquées, les classements et la simulation de paris.
Les garde-fous demandés tiennent : aucune fusion d'équipes sur ressemblance de nom,
aucune prédiction réécrite, aucun score contradictoire tranché sans preuve, aucune
donnée inventée, aucune value bet autorisée sans cote fraîche et calibration validée.

Ce qui n'est **pas démontré** : une rentabilité. Le backtest donne 52,048 % de bonnes
issues sur 14 502 règlements, soit un avantage modeste sur la référence « domicile »
(44,23 %), mais le Brier (0,592994) et le log-loss (0,994247) restent à peine
meilleurs qu'un modèle naïf, et la calibration n'apporte aucun gain mesurable
(mode `identity`). Aucune CLV n'est mesurable : zéro cote réellement prise.

**Verdict global : consolidé et mesuré, performance non validée.**

---

## 2. Périmètre, méthode et interdits respectés

- Périmètre : dépôt `~/MatchIQ`, base locale SQLite, serveur local `uvicorn` sur
  `127.0.0.1:8013`, frontend statique.
- Méthode : pour chaque écart, reproduction, identification de la cause, correction
  locale réversible, test de non-régression, mesure, puis documentation.
- Interdits respectés : pas de suppression d'historique, pas de réinitialisation de
  base, pas d'écrasement de scores contradictoires, pas de fusion par nom, pas de
  modification rétroactive de prédiction, pas de donnée inventée, pas d'appel payant,
  pas de déploiement, pas de commit/push, pas de pari réel, pas de compte externe modifié.
- Sauvegarde préalable : `.matchiq-backups/pre-v4-consolidation-20261129T125820Z.sqlite3`.
- Commit courant : `6f4b1f0` (« Prepare MatchIQ for public deployment »), arbre de
  travail modifié uniquement par les corrections de cette campagne.

---

## 3. Inventaire réel des données

| Population | Valeur mesurée |
|---|---|
| Rencontres (`matches`) | 4 433 |
| Rencontres historiques (`historical_matches`) | 31 885 |
| Rencontres passées | 3 333 |
| Rencontres futures | 1 100 |
| Résultats confirmés | 1 418 |
| Rencontres passées sans score | 1 915 |
| Scores partiels | 0 |
| Compétitions dans le périmètre du moteur | 542 |
| Compétitions avec prédictions | 44 |
| Équipes canoniques / alias | 6 560 / 12 163 |
| Alias sans preuve | 0 |
| Joueurs (`player_match_stats`) | 782 joueurs / 8 020 lignes |

Les 1 915 rencontres passées sans score ne sont pas des erreurs silencieuses : elles
sont classées (1 698 `no_result_found`, 157 `duplicate_fixture`, 47
`result_available_in_history`). **Statut : VALIDÉ.**

---

## 4. L'écart 1 674 / 1 876 expliqué

Les deux chiffres ne comptent pas la même population :

- 1 674 = rencontres passées dont le résultat n'a pas été retrouvé par la source
  (`no_result_found` seul) ;
- 1 876 = toutes les rencontres passées sans score, y compris les doublons de
  calendrier et les résultats disponibles dans l'historique mais non recopiés.

Après classement, 1 902 lignes sont expliquées (1 698 + 157 + 47), sans modifier un
seul score. **Statut : VALIDÉ.**

---

## 5. Scores contradictoires : ce qui est réparable, ce qui ne l'est pas

45 conflits restent **ouverts** dans `matchiq_match_conflicts` :

| Champ | Conflits ouverts |
|---|---|
| `kickoff` | 22 |
| `score` | 11 |
| `home_score` | 5 |
| `away_score` | 7 |

Aucun n'a été tranché : sans source externe vérifiable (quota API-Football épuisé),
choisir reviendrait à inventer une vérité. Les deux valeurs sont conservées, la
rencontre reste hors des populations de règlement automatique tant qu'un arbitrage
documenté n'existe pas. Un audit complémentaire (`matchiq_fixture_resolution`)
recense 34 lignes de résolution à revoir.

**Statut : PARTIELLEMENT VALIDÉ — bloqué par les données.**

---

## 6. Scores présents sur des rencontres futures

12 rencontres à venir portent déjà un score (Real Madrid–Alavés 1-2, Levante–Racing
1-3, Betis–Rayo 0-1, etc.). Ces valeurs ne peuvent pas être des résultats : elles
proviennent d'un calendrier réutilisé ou d'une réponse fournisseur mal alignée.

Traitement : mise en quarantaine (script `matchiq_v4_quarantine_future_scores.py`),
exclusion de tout règlement et de tout backtest, signalement dans la carte « Santé
des données ». Aucune suppression, aucune correction devinée.

**Statut : VALIDÉ (traitement) — cause fournisseur non corrigeable localement.**

---

## 7. Historique des prédictions et non-régression

- 14 916 prédictions de backtest, 14 502 réglées, 2 417 rencontres distinctes.
- Aucune prédiction passée n'a été modifiée : les rejeux créent de nouvelles lignes,
  l'ancienne valeur reste lisible dans `predictions` / `prediction_outcomes`.
- Les tests couvrent l'immuabilité (`recommendation_fingerprint`, `MODEL_SIGNATURE`,
  `probability_checks`) et l'absence de réécriture d'issue.

**Statut : VALIDÉ.**

---

## 8. Backtest final

| Indicateur | Valeur |
|---|---|
| Prédictions évaluées | 14 916 |
| Règlements utilisés | 14 502 |
| Rencontres uniques | 2 417 |
| Fenêtre | 2025-11-01 → 2026-11-29 |
| Exactitude 1X2 | 52,048 % |
| Référence « domicile » | 44,23 % |
| Brier | 0,592994 (IC 0,580526–0,605461) |
| Log-loss | 0,994247 |
| Validation | chronologique, cutoff = coup d'envoi |
| Probabilité utilisée | `probability_raw`, sans calibration appliquée |

Lecture honnête : l'écart à la référence domicile est réel mais faible ; le Brier et
le log-loss restent proches d'un modèle naïf. Rien ici ne prouve une rentabilité.

**Statut : VALIDÉ (mesure) / NON VALIDÉ (performance).**

---

## 9. Calibration

- 12 lignes de calibration ; `home_win` et `away_win` en mode `identity`
  (`validated`), les autres marchés `rejected`.
- « Identity » signifie : aucune transformation appliquée, donc aucun gain démontré ;
  cela autorise la prédiction, pas une promesse de justesse.
- Les recommandations n'acceptent que les marchés calibrés validés.

**Statut : PARTIELLEMENT VALIDÉ.**

---

## 10. Cotes, marge et CLV

| Mesure | Valeur |
|---|---|
| Observations de cotes | 1 861 |
| Rencontres avec cotes | 19 |
| Bookmakers distincts | 9 |
| Marchés normalisés | 1x2 135, over/under 564, double chance 477, BTTS 280 |
| Doublons / cotes invalides | 0 / 0 |
| Cotes capturées après coup d'envoi | 0 |
| Clôtures confirmées (≤ 90 min) | 95 séries, 1 rencontre |
| Cotes réellement prises | 0 |
| Observations CLV | 0 |

La règle de clôture (≤ 90 minutes avant le coup d'envoi) est appliquée. Une clôture
confirmée ne suffit pas : sans cote prise enregistrée, la CLV reste non mesurable.

**Statut : BLOQUÉ PAR LES DONNÉES (CLV), VALIDÉ (qualité des snapshots).**

---

## 11. Recommandations et valeur

- `/api/recommendations/bets` : cache persistant, TTL 300 s, clé = paramètres +
  empreinte des entrées. Défaut de conception corrigé : la table
  `matchiq_odds_cache` est désormais créée **avant** le calcul de l'empreinte, sinon
  la clé changeait au premier appel.
- Mesure : 54,2 s à froid, 11,5 ms à chaud (p50 sur 10 lectures).
- Résultat actuel : 508 prédictions calculées (`duration_ms` 54 192 côté serveur),
  **0 recommandation publiée** — cotes
  fraîches et calibration validée exigées, conditions non réunies.
- Betting Intelligence (`/api/v3/decisions/upcoming`) : 8 rencontres, 2 candidats
  valeur, 4 abstentions. Les candidats reposent sur des cotes issues de books
  différents ; ce fait était calculé (`mixed_bookmakers`) mais invisible dans le
  verdict. Correction : raison `cotes_bookmakers_melanges` ajoutée au verdict et
  libellé dans l'interface, sans changer le calcul ni promettre un gain.
- 15,3 s à froid, 19,3 ms à chaud pour ce même endpoint.

**Statut : VALIDÉ (garde-fous) ; Betting Intelligence VALIDÉ avec réserve explicite.**

---

## 12. Joueurs, absences, compositions

- 782 joueurs / 8 020 lignes ; Premier League 7 910 lignes / 674 joueurs /
  224 134 minutes ; Championship 40 lignes et League Two 70 lignes avec 0 minute.
- 922 notes de joueurs, dont 468 avec au moins 450 minutes.
- Absences : 18 événements (17 blessure/sortie, 1 suspension) sur 4 équipes.
- Compositions officielles : **0** — `--apply` échoue sur
  `ApiFootballError: Plafond local API-Football atteint (20 requêtes/jour)`.
- Classement des joueurs : 25 lignes, Haaland 1er (979 min, 71,7 % de titularisation,
  fiabilité 54,7 %), source FPL publique.

**Statut : PARTIELLEMENT VALIDÉ ; compositions BLOQUÉ PAR LE FOURNISSEUR.**

---

## 13. Classements officiels et santé des données

- Route locale en lecture seule : `GET /api/rankings/official-standings?competition=`
  (formats football-data.org et API-Football), 3 tests dédiés.
- 5 compétitions, 96 équipes, 0 incohérence, dernière observation
  `2026-11-29T10:15:51Z` (< 24 h).
- L'interface utilise ce cache en repli avec la source et la date affichées, au lieu
  d'appeler SportAPI.
- Carte « Santé des données » alimentée par `/api/v4/health` : 4 433 rencontres,
  31 885 lignes historiques, 1 915 passées sans score, 12 scores futurs en
  quarantaine, 45 conflits ouverts, dernière synchronisation, statut `CRITICAL`
  expliqué comme données isolées et non comme panne.

**Statut : VALIDÉ.**

---

## 14. API, performance et scheduler

- 10 routes V4 répondent 200 (health 19–23 ms, movement 4,5 ms, stake 20 ms,
  portfolio POST, drawdown, model/performance, rankings, analysis-history,
  player-impact). `clv` répond `closing_unavailable` : correct, pas un bug.
- `GET /api/v4/risk/portfolio` renvoie 404 car la route est en POST : comportement
  attendu, documenté.
- Pagination `/api/matches` optionnelle (`limit`/`offset`) ; sans paramètre, réponse
  complète pour ne pas casser `frontend/index.html`.
- Scheduler : 6 tâches cron auditées, verrous présents, exécution idempotente ;
  `_finalize_status()` corrige les statuts nuls. Dépend de la machine allumée : pas
  de service 24/7.

**Statut : VALIDÉ (API) ; scheduler PARTIELLEMENT VALIDÉ (infrastructure).**

---

## 15. Interface et parcours navigateur

15 parcours vérifiés dans le navigateur réel (Chromium local, API de prévisualisation) :

| Parcours | Statut | Preuve |
|---|---|---|
| Initialisation | VALIDÉ | KPI 4 433 / 1 089 / 10, « CALENDRIER CONNECTÉ », console vide, appels 2xx |
| Dashboard | VALIDÉ | KPI, formes, prochains matchs rendus |
| Match Center | VALIDÉ | 1 089 cartes |
| Analyse avancée | VALIDÉ | Brighton–Newcastle : λ 1,633/1,422, 1 640 résultats, sommes 1X2/DC/BTTS = 1, queue 1,57e-6, `odds_missing` |
| Panneau Contexte/limites/décision | CORRIGÉ | Panneau vide (JS manquant, puis séquences d'échappement littérales) ; après correction mode, décision, explications, limites, absences, versions affichés |
| Betting Intelligence | VALIDÉ | Clic réel : 8 rencontres, 2 candidats, 4 abstentions |
| Cotes & Value | VALIDÉ | Comparateur et abstentions affichés |
| Paris simulés | VALIDÉ | Solde 1 000 €, ROI N/D, export CSV |
| Laboratoire | VALIDÉ | λ 0,266574/4,69 → 0,4 % / 2 % / 97,6 % |
| Analyste IA | VALIDÉ | Réponse qwen3:14b (≈60 s ; repli à 45 s) |
| Intelligence unifiée | VALIDÉ | 782 / 674 joueurs, 1 contexte individuel, 10 collectifs, 409 après coup d'envoi |
| Classements | VALIDÉ | Ligue 1, 18 lignes, source API-Football |
| Tactique & joueurs | VALIDÉ | 25 lignes, Haaland 1er |
| Sources / santé | VALIDÉ | Carte santé complète, CRITICAL expliqué |
| État d'erreur du classement joueurs | PARTIELLEMENT VALIDÉ | Message corrigé, non rejoué en panne réseau |

Deux défauts d'interface ont été corrigés pendant cette passe : le panneau
« Contexte, limites & décision » restait vide car son JavaScript n'était pas
branché (et une première insertion contenait des `\n` littéraux cassant le script),
et les candidats valeur issus de books mélangés n'affichaient pas leur réserve.

**Statut : VALIDÉ, une réserve.**

---

## 16. Tests, fichiers de preuve et limites

- Suite complète : `PYTHONPATH=. .venv/bin/python -m pytest backend/tests -q
  -p no:cacheprovider` → **567 passed, 0 échec**, 6,84 s (Python 3.11.9).
- Tests de non-régression ajoutés : classements officiels (3), cache des
  recommandations, audit V4 (22).
- Preuves : `reports/matchiq_v4/{final_summary,data_quality,backtest_final,odds_audit,api_performance,api_routes,cache_restart,scheduler_audit,test_results}.json`.
- Limites assumées :
  - quota API-Football (20 req/jour) : compositions et rafraîchissement impossibles ;
  - 23 conflits de score et 22 d'horaire non tranchés ;
  - 12 scores futurs en quarantaine, cause fournisseur ;
  - 0 cote prise : CLV non mesurable ;
  - couverture joueurs inexploitable hors Premier League ;
  - 0 prédiction live réglée ;
  - scheduler dépendant de la machine allumée ;
  - mesures locales, sans charge concurrente ni test multi-utilisateurs.

**Verdict final : système consolidé, mesuré et honnête sur ses limites ; la
performance prédictive et la rentabilité restent non démontrées.**
