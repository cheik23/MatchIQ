# Liaison statistiques joueurs / matchs — MatchIQ 3.1

## Périmètre

- **8 020** lignes dans `player_match_stats`.
- **7 910** lignes FPL, du 21 août au 29 novembre 2026.
- **110** lignes KickoffAPI, toutes datées du 31 octobre 2026.
- Table additive : `matchiq_player_match_links`.

## Trois niveaux, sans modifier les données source

| Niveau | Lignes | Part | Règle |
|---|---:|---:|---|
| `confirmed` | **1 402** | **17,48 %** | `fixture_key` identique à un match historique |
| `probable` | **621** | **7,74 %** | même jour + même équipe normalisée, candidat unique |
| `unresolved` | **5 997** | **74,78 %** | aucune correspondance unique |
| **Total** | **8 020** | 100 % | |

La couverture confirmée est identique à l'inventaire P0 (1 402), ce qui est attendu : les nouvelles insertions historiques ne créent pas de `fixture_key` pour les statistiques FPL. Les 621 correspondances « probables » sont volontairement plus strictes que les 1 611 correspondances date + équipe de l'inventaire : les candidats multiples ne sont pas acceptés.

## Pourquoi 5 997 lignes restent non résolues

- Les statistiques FPL couvrent des rencontres dont l'identifiant de fixture n'est pas présent dans `historical_matches`.
- Les libellés d'équipes FPL ne sont pas tous aliasés vers le référentiel canonique.
- Les doublons de fixtures historiques créent plusieurs candidats pour un même jour/équipe ; le niveau `probable` les rejette.
- Certaines lignes FPL ont une `fixture_date` postérieure à la dernière rencontre historique rattachée (jusqu'au 29 novembre 16:30), donc aucune correspondance historique.

## Garanties

- Les statistiques non rattachées ne sont **pas** injectées dans le moteur individuel : la table de liens est une table d'audit séparée.
- Les données source (`stats_json`, `raw_json`, `fixture_external_id`) sont conservées telles quelles.
- La clé primaire `(source, player_key, fixture_date, team_name)` empêche les doublons de liaison.
- Une réexécution met à jour le niveau et la preuve sans créer de nouvelle ligne.

## Tests

Le test `test_player_links_have_three_distinct_levels` vérifie :

- 1 liaison confirmée par clé exacte ;
- 1 liaison probable par date + équipe ;
- 1 liaison non résolue pour une autre date ;
- 3 lignes au total, sans doublon.

## Limites

- Aucun identifiant de fixture FPL/KickoffAPI n'est disponible pour les 5 997 lignes non résolues.
- Les 621 liaisons probables ne doivent pas être utilisées sans contrôle humain.
- Les compositions et absences restent absentes (`lineups = 0`, `availability_events = 0`), donc le moteur individuel reste partiel.
