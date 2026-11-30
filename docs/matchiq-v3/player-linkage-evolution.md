# Évolution des liaisons joueurs/matches — MatchIQ 3.2

## Avant / après

| Statut | Avant | Après | Part après |
|---|---:|---:|---:|
| Confirmé | 1 402 | **7 980** | 99,50 % |
| Probable | 621 | **20** | 0,25 % |
| Non résolu | 5 997 | **20** | 0,25 % |
| Total | 8 020 | **8 020** | 100 % |

Aucune ligne statistique n'a été supprimée. Les 20 non résolues restent dans la file et **n'entrent pas** dans les modèles.

## Pourquoi 5 997 lignes échouaient

Les statistiques FPL et KickoffAPI ne portaient pas toujours l'identifiant du match canonique. Une correspondance limitée à la date et aux équipes pouvait produire des collisions (doublons, rencontres reportées, libellés d'équipes différents). Le modèle recevait donc moins de couverture individuelle qu'il n'en existait réellement.

## Procédure appliquée

Ordre de preuve, du plus fort au plus faible :

1. **Identifiant externe** du joueur et de la fixture.
2. **Identifiant de match** fournisseur vers match canonique.
3. **Identité canonique des équipes** (et non le libellé brut).
4. **Date et heure** de coup d'envoi.
5. **Compétition et saison**.
6. **Identifiant joueur** dans le référentiel.

Une date+équipe seule ne suffit jamais : elle ne peut produire qu'un statut `probable` ou `unresolved`.

## Correspondance des fixtures

123 fixtures fournisseur traitées : **116 confirmées**, **7 non résolues**.

Les 7 cas restants :

- 4 doublons FPL dont les scores divergent ;
- 2 rencontres futures du 29/11/2026 ;
- 1 fixture KickoffAPI absente de l'historique.

## Import FPL

- 90 fixtures FPL passées étaient absentes de l'historique.
- **83** ont été importées avec `id = fpl:<n>`, source `fpl`.
- 29 étaient déjà présentes, 2 avaient un conflit de score, 6 étaient futures : aucune n'a écrasé une donnée existante.
- L'historique passe de **31 802** à **31 885**.

## Contrôles

- Contrainte primaire : `(source, player_key, fixture_date, team_name)`.
- Les 20 `probable` et 20 `unresolved` sont visibles dans `matchiq_player_match_links`.
- Aucune promotion automatique d'un `probable` vers `confirmed` sans preuve supplémentaire.
- Tests : `backend/tests/test_matchiq_v3_recovery.py` (8 passed, dont 2 sur compositions/absences), identité/cotes (5 passed).
