# Récupération des résultats historiques — MatchIQ 3.1

**Date d'exécution :** 29 novembre 2026, 05:31 UTC  
**Base :** `backend/matchiq.sqlite3`  
**Fenêtre demandée :** 1er → 28 novembre 2026  
**Sauvegarde avant écriture :** `.matchiq-backups/pre-v3.1-20261129T053123Z.sqlite3` (intégrité `ok`)

## Résultat en une phrase

Les sources ont fourni **2 535 résultats finaux**. **974 scores manquants** ont été importés dans `matches`, **75 scores existants** ont été confirmés sans modification, et **1 246 résultats sans fixture correspondante** ont été ajoutés à `historical_matches`. Aucun score existant n'a été écrasé.

## Sources réellement interrogées

| Source | Lignes finales | Statut | Limite observée |
|---|---:|---|---|
| football-data.org | 318 | succès | 1er–28 novembre, compétitions autorisées |
| ESPN | 1 119 | succès | 38 compétitions, aucun échec |
| API-Football | 1 098 | succès partiel | seule la date du **28 novembre** était accessible au forfait gratuit |
| **Total** | **2 535** | | |

API-Football a renvoyé 1 090 résultats datés du 28 novembre et 8 du 27 novembre. Les 22, 23, 24, 25, 26 et 27 novembre ont été refusés par le fournisseur avec le message « Free plans do not have access to this date ». Aucun résultat n'a été inventé pour ces dates.

OpenFootball n'a pas été utilisé pour novembre 2026 : sa saison disponible s'arrête au 20 septembre 2026.

## Plan et application

| Action | Nombre |
|---|---:|
| Mises à jour de scores NULL | **974** |
| Confirmations de scores identiques | **75** |
| Nouveaux résultats historiques | **1 246** |
| Résultats déjà présents dans l'historique | 0 |
| Conflits de score | **0** |
| Lignes ambiguës non appliquées | **27** |
| Lignes ignorées (statut non final) | 0 |

Les 1 246 insertions historiques se répartissent ainsi : API-Football 1 027, ESPN 166, football-data.org 53. Elles concernent des rencontres sans fixture dans `matches`, principalement des compétitions secondaires et des rencontres du 28 novembre.

## Couverture des 2 873 fixtures passées sans score

| Catégorie | Nombre |
|---|---:|
| Score importé (`resolved`) | **974** |
| Aucun résultat trouvé (`no_result_found`) | **1 671** |
| Doublon de fixture (`duplicate_fixture`) | **181** |
| Résultat déjà présent dans l'historique | **47** |
| Résultat présent mais non appliqué (`result_unmatched`) | 0 |
| Identité ambiguë (`identity_ambiguous`) | 0 |
| **Total des anciennes fixtures** | **2 873** |

À 06:10 UTC, deux rencontres supplémentaires du calendrier avaient passé le coup d'envoi sans score : le total courant des fixtures passées sans score est **1 901**, dont **1 673** `no_result_found`, 181 doublons et 47 résultats déjà dans l'historique.

Les 27 lignes ambiguës du plan correspondent à des paires de fixtures ESPN + OpenFootball partageant la même identité ; elles n'ont pas été appliquées et restent dans la catégorie `duplicate_fixture`.

## Traçabilité et réversibilité

- Chaque mise à jour a laissé une observation dans `matchiq_match_observations` (`observation_kind = refresh`) : **12 824 observations de type `refresh`** (14 852 observations toutes origines confondues).
- Chaque lien fournisseur est conservé dans `matchiq_match_sources` : **4 997 liens de fixtures** (33 848 liens toutes entités) après rétro-remplissage et calendrier.
- Les scores initiaux sont conservés dans `matchiq_fixture_resolution.previous_home_score` / `previous_away_score`.
- Les observations identiques ne sont pas dupliquées : une seconde exécution du plan produit des confirmations, pas de nouvelles écritures.
- La table `matchiq_fixture_resolution` contient **2 940 lignes** : 2 873 fixtures initiales + 65 confirmations de fixtures déjà scorées + 2 rencontres du calendrier devenues passées sans score.

## Tests

`backend/tests/test_matchiq_v3_recovery.py` couvre :

1. import d'un score NULL puis confirmation sans écrasement ;
2. isolement d'un score divergent avec conservation du score initial ;
3. insertion historique idempotente ;
4. trois niveaux de liaison joueur.

Résultat : **4 passed**. Suite complète : **511 passed, 1 warning**.

## Limites

- Les résultats du 2 au 27 novembre ne sont disponibles que via football-data.org et ESPN ; les compétitions non couvertes restent sans résultat.
- 1 673 fixtures ne peuvent pas être résolues gratuitement avec les sources actuelles (1 671 au moment de l'application).
- 181 fixtures sont des doublons d'identité et ne doivent pas être agrégées avant arbitrage.
- 47 résultats existent dans `historical_matches` mais ne sont pas rattachés à une fixture de `matches`.

## Intégrité

`PRAGMA integrity_check = ok` et `PRAGMA foreign_key_check` sans ligne après l'application.
