# MatchIQ 2.0 — Traçabilité des prédictions

Module : `backend/app/v2/journal.py`. Tables : `predictions`,
`prediction_outcomes`, `calibration_models` (toutes additives).

> **Mise à jour du 28/11/2026.** Le journal live est prouvé de bout en bout par
> `backend/tests/test_matchiq_v2_live_journal.py` (base isolée, match de test à
> coup d'envoi futur) : création (6 marchés), probabilités et version de modèle
> enregistrées, cutoff, import du résultat, règlement 6/6, métriques,
> historique, idempotence. **Une prédiction live ne peut plus être enregistrée
> après le coup d'envoi** : `record_predictions` retourne 0 et la route répond
> 409 (`journal._started`). En réel : **12 lignes `is_backtest = 0`** sur deux
> matchs (Everton–Liverpool en fusion, Udinese–Fiorentina en collectif seul),
> 8 046 lignes de backtest séparées. Détail :
> `finalization-report.md` §5.
>
## 1. Journal immuable

Chaque prédiction écrite conserve :

| Champ | Contenu |
|---|---|
| `prediction_id` | identifiant stable (hash match + marché + sélection + version) |
| `fixture_key` | clé indépendante des sources (compétition + équipes + jour) |
| `match_id`, `competition`, `home_team`, `away_team` | contexte |
| `kickoff` | coup d'envoi |
| `created_at` | date d'émission |
| `model_version` | `matchiq-2.0.0` (ou version testée) |
| `inputs_hash` | empreinte des entrées du contexte |
| `market`, `selection`, `probability_raw` | probabilité brute |
| `probability_low`, `probability_high` | intervalle p5–p95 |
| `mode` | `full` / `collective_only` / `abstain` |
| `data_coverage` | part de couverture |
| `odds` (si connue) | cote au moment de l'émission |
| `is_backtest` | sépare réel et historique |

**Immutabilité** : une contrainte d'unicité
(`fixture_key`, `market`, `selection`, `model_version`) empêche toute réécriture
silencieuse. Une correction doit changer de version de modèle : elle crée de
nouvelles lignes, les anciennes restent lisibles. Vérifié par
`test_journal_versioning_keeps_history`.

Le journal n'est écrit que pour les prédictions **émises avant le coup d'envoi**
(la route pré-match refuse les matchs commencés). Les prédictions historiques
rejouées par le backtest portent `is_backtest = 1` : elles ne sont jamais
présentées comme des prédictions réellement publiées à l'époque.

## 2. Règlement

`settle_fixture(conn, match, home_score, away_score)` :

- crée une ligne `prediction_outcomes` par prédiction (PK = `prediction_id`) ;
- `settled` ∈ {0,1}, `brier` = (p − résultat)², `log_loss` = −log(p_réel) ;
- idempotent : un second règlement ne duplique rien et ne modifie pas
  l'historique (test dédié).

`selection_settles` couvre : 1X2, double chance, over/under 0,5 à 4,5, BTTS.
Un marché inconnu retourne `None` : il n'est **jamais** réglé au hasard.

`settle_all_finished(conn)` traite les matchs de `matches` ayant un score.

La saisie manuelle Winamax reste totalement indépendante : aucune table, route
ou contrainte du journal ne la modifie.

## 3. Métriques de suivi

`journal_summary` calcule sur les prédictions réglées :

- volume, réglées, en attente, correctes ;
- **accuracy**, **Brier moyen**, **log loss moyen** ;
- ventilation par marché ;
- calibration : probabilité moyenne prévue vs fréquence observée par tranche.

Exposition API :

| Route | Contenu |
|---|---|
| `GET /api/v2/journal?limit=` | prédictions réelles + résumé |
| `POST /api/v2/journal/settle` | règlement des matchs terminés |
| `GET /api/v2/validation` | dernier backtest + journal + calibrations |
| `GET /api/v2/coverage` | volumes réellement couverts |

## 4. État actuel

- `predictions` : **0** avant travaux, alimenté désormais par la route
  pré-match (et par le backtest avec `is_backtest = 1`).
- Aucune prédiction historique n'a été rétro-générée : il serait malhonnête de
  fabriquer un historique d'émissions qui n'a pas eu lieu.
- Les métriques de qualité proviennent donc, à ce stade, du **backtest
  reproductible** (`backtest-report.md`), pas d'un track record live.

## 5. Ce qu'il reste à faire pour un suivi live complet

1. Un job quotidien appelle `/api/v2/journal/settle` (ou
   `settle_all_finished`) après import des résultats.
2. Un export CSV/JSON périodique pour archivage externe.
3. Un affichage de la calibration (10 tranches) dans l'interface.
4. L'enregistrement des cotes réelles au moment de l'émission, pour calculer un
   rendement honnête (aucune cote historique n'est disponible aujourd'hui).

Ces éléments ne bloquent pas l'immutabilité ni le règlement, déjà opérationnels.
