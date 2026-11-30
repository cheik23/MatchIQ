# Réconciliation des fixtures — MatchIQ 3.1

## Périmètre

- 2 873 fixtures passées sans score au départ.
- 2 535 résultats finaux collectés.
- 55 groupes d'identité historiques (50 doublons exacts, 5 conflits de score).
- 1 142 fixtures futures après actualisation du calendrier.

## Règles appliquées

1. Un résultat n'est retenu que si la source déclare explicitement la rencontre terminée :
   - football-data.org : `FINISHED`, `AFTER_EXTRA_TIME`, `PENALTY_SHOOTOUT` ;
   - ESPN : statut `post` et `completed = true` ;
   - API-Football : `FT`, `AET`, `PEN`.
2. Un identifiant fournisseur déjà lié est prioritaire.
3. Sinon, l'identité canonique doit être **unique** : famille de compétition + jour UTC + équipes normalisées.
4. Une fixture déjà scorée n'est jamais modifiée : un désaccord part dans `matchiq_match_conflicts`.
5. Un résultat sans fixture n'est inséré dans `historical_matches` que s'il n'existe pas déjà avec la même identité.

## Bilan du plan

| Action | Nombre |
|---|---:|
| Mise à jour d'une fixture NULL | 974 |
| Confirmation d'un score identique | 75 |
| Insertion historique | 1 246 |
| Conflit de score | 0 |
| Ambiguïté (plusieurs fixtures) | 27 |
| Ligne non finale | 0 |

## Conflits ouverts

| Origine | Nombre |
|---|---:|
| Conflits antérieurs à 3.1 | 12 |
| Conflits créés par le calendrier (doublons de sources) | 18 |
| **Total ouvert** | **30** |

Aucun conflit de score historique n'a été créé pendant la récupération : les 974 écritures concernaient des champs NULL. Les 30 conflits ouverts sont des divergences de métadonnées ou de liens, pas des scores historiques écrasés.

## Résultats non rattachés

- 47 fixtures ont un résultat disponible dans `historical_matches` mais pas dans `matches` : elles sont classées `result_available_in_history`.
- 27 résultats ambigus n'ont pas été appliqués.
- 1 673 fixtures restent `no_result_found` (1 671 au moment de l'application, 2 rencontres ayant passé le coup d'envoi depuis).
- 181 fixtures sont des doublons potentiels.

## Liens fournisseurs

- 3 296 liens de fixtures existaient avant 3.1.
- 196 liens ont été ajoutés par la récupération des résultats.
- 160 liens ont été rétro-remplis depuis les identifiants maîtres.
- 1 345 liens ont été enregistrés par le calendrier.
- Total : **4 997 liens de fixtures** (33 848 liens toutes entités) dans `matchiq_match_sources`.

## Vérifications

- `matchiq_fixture_resolution` : 2 940 lignes, aucune fixture passée sans catégorie.
- `matchiq_match_observations` : 14 852 observations, dont 12 824 de type `refresh`.
- Aucun score historique non nul n'a été modifié par `apply_result_plan`.
- Les tests de non-régression et les 4 tests de récupération passent.
