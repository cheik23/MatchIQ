# MatchIQ 2.0 — Rapport de reconstruction

> **Suite :** l'état opérationnel final (données individuelles réelles, modes de
> fusion, backtest commun, journal live, actualisation, validation visuelle) est
> décrit dans `finalization-report.md` (28/11/2026).
>
Date : 2026-11-28. Périmètre : dépôt local `~/MatchIQ`. Aucun déploiement, aucune
base distante, aucune API payante, intégration Winamax manuelle inchangée.

## 0. Sauvegardes et réversibilité

| Sauvegarde | Taille | Moment |
|---|---|---|
| `backend/matchiq.sqlite3.backup-before-v2-20261128-152758` | 37 564 416 o | avant tout essai |
| `backend/matchiq.sqlite3.backup-before-v2-apply-20261128-154857` | 37 756 928 o | juste avant l'application réelle |

Toutes les migrations sont **additives** (`CREATE TABLE IF NOT EXISTS`,
`ALTER TABLE ADD COLUMN` conditionnel). Aucune table existante n'a été
supprimée, aucune ligne de `historical_matches` n'a été modifiée :
30 352 lignes avant = 30 352 lignes après.

Retour arrière : arrêter l'API, `cp` de la sauvegarde datée sur
`backend/matchiq.sqlite3`. Les tables `v2` disparaissent avec le fichier.

## 1. Ce qui a été créé

### Socle `backend/app/v2/`

| Fichier | Rôle |
|---|---|
| `db.py` | connexion SQLite (row factory, WAL, clés étrangères) |
| `schema.py` | DDL additive, `ensure_v2_schema`, `backfill_registry`, `normalize_key` |
| `team_registry.py` | identifiant canonique, alias contextuels, refus des ambiguïtés |
| `player_registry.py` | postes, appartenances, doublons candidats, couverture |
| `player_intelligence.py` | profils joueurs par 90 min, forme 3/5/10, fiabilité |
| `team_intelligence.py` | forces attaque/défense, Elo, forme, chargement des résultats |
| `goals_model.py` | Dixon-Coles, grille de scores, marchés, ρ, intervalles |
| `unified_context.py` | fusion joueurs ↔ équipes, contexte par match, abstention |
| `journal.py` | journal immuable des prédictions + règlement + métriques |
| `inventory.py` | inventaire des données, éligibilité au backtest |

### Scripts

- `scripts/matchiq_v2_init.py` : schéma + référentiels + profils + inventaire (idempotent).
- `scripts/matchiq_v2_backtest.py` : backtest walk-forward reproductible, sans fuite.

### API (`backend/app/main.py`)

- `GET /api/v2/analysis/{match_id}/context` — contexte unifié complet.
- `GET /api/v2/coverage` — référentiels, joueurs, contextes.
- `GET /api/v2/journal` — prédictions réelles + résumé (Brier, log loss).
- `POST /api/v2/journal/settle` — règlement des matchs terminés.
- `GET /api/v2/validation` — dernier backtest + calibration.
- `GET /api/predictions/pre-match/{id}` : refuse désormais un match commencé
  (409), construit le contexte unifié, enregistre la prédiction dans le journal.

## 2. Ce qui a été corrigé dans l'existant

| Fichier | Défaut | Correction |
|---|---|---|
| `backend/app/prediction_engine.py` | prior défensif domicile appliqué à la mauvaise moyenne | `home_defence` utilise la moyenne **encaissée à l'extérieur** adverse (`away_mean`) |
| idem | forme calculée mais jamais utilisée | `_form_effect` borné ±0,10 injecté dans les λ |
| idem | marchés étiquetés par parsage de libellé (Over 0,5 → « 2,5 ») | délégation à `v2.goals_model` : clé + seuil + libellé produits ensemble |
| idem | pas d'entrée pour les λ fusionnés | paramètre optionnel `context=` (rétro-compatible) |
| `frontend/matchiq-best-choices.js` | seuil inventé `2,5` quand absent | seuil lu dans la clé (`over_0_5`), marché refusé si seuil inconnu |
| idem | classement par probabilité brute (90 % en tête) | les marchés saturés (> 85 %) sont écartés du classement |
| idem | libellés réinterprétés côté client | libellé serveur prioritaire |
| `backend/app/main.py` | matchs commencés prédits | garde `kickoff > now` (409) |
| `backend/app/main.py` | prédictions non conservées | écriture dans `predictions` avant le coup d'envoi |

## 3. État réel de la base après application

- `historical_matches` : **30 352** (inchangé).
- `teams` : 6 560 · `team_aliases` : 12 161 · `competitions` : 513.
- `fixtures` : 33 060 · file de revue d'identités : 29.
- Joueurs : 2 766 ; reliés à une équipe : 215 ; avec stats de match : 137 ;
  avec stats de saison : 888 ; sans aucune statistique : 1 878 (67,9 %).
- `player_match_stats` : 353 lignes sur 78 matchs, 243 lignes avec xG.

## 4. Résultats avant / après (mesurés)

| Mesure | Avant | Après |
|---|---|---|
| Tests exécutés | 442 réussis, 2 échecs | **471 réussis, 2 échecs** (mêmes 2, préexistants) |
| Matchs admissibles au backtest | ~2 687 évalués | 28 118 admissibles (diagnostic), backtest reproductible |
| Identités d'équipes | fragmentées (Bayer 04 / Bayer) | référentiel canonique + 12 161 alias |
| Traçabilité des prédictions | aucune | journal immuable, versionné, réglable |
| Forme récente | calculée, ignorée | intégrée aux λ (±0,10) |
| Marchés de buts | libellés faux | clé/seuil/libellé uniques, testés |

Les deux échecs restants sont **préexistants** : les fixtures de test de
`test_matchiq_virtual_betting.py` utilisent un coup d'envoi au 2026-11-10,
désormais passé, ce qui déclenche la garde `capture_after_kickoff`. Ils ne
proviennent pas des modifications 2.0 (mêmes échecs avant travaux) et n'ont pas
été « corrigés » en désactivant l'assertion : le comportement attendu du test
(l'ancien message) n'est plus celui du code, qui refuse plus tôt.

## 5. Choix techniques assumés

1. **Fusion par écart, pas par substitution.** Les forces collectives restent le
   niveau ; les joueurs n'ajoutent qu'un écart entre XI probable et XI de
   référence. Δ = 0 ⇒ modèle collectif exact : aucun double comptage des buts.
2. **Aucune donnée inventée.** Pas de xG estimé, pas de composition supposée,
   pas de blessure fictive. Une absence n'est utilisée que si elle est observée
   avant le coup d'envoi.
3. **Abstention explicite** quand l'historique est insuffisant (< 20 résultats)
   ou l'identité non résolue. Le moteur ne « devine » pas.
4. **Fusion défensive désactivée** (`delta_defence = 0`) : le coefficient κ
   n'est pas estimable avec 353 lignes de statistiques joueurs. Le champ est
   exposé comme `unavailable` plutôt que rempli arbitrairement.

## 6. Limite centrale

La fusion est **implémentée, testée et branchée**, mais **inerte sur les
données réelles** : seuls 215 joueurs sont rattachés à une équipe et 137 ont des
statistiques de match, tous issus d'une seule source. Le backtest le montre :
fusion ≡ collectif seul. Voir `remaining-limitations.md` pour le plan
d'ingestion (adaptateurs fournisseurs, sans dépense).
