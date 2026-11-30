# Compositions et disponibilités — MatchIQ 3.2

## Résultat de la collecte

| Élément | Valeur | Source | Statut |
|---|---:|---|---|
| Compositions confirmées | **0** | API-Football `fixtures/lineups` | aucun XI publié |
| Compositions probables | **0** | — | non fabriquées |
| XI de référence | **0** | — | absent |
| Remplaçants | **0** | — | absent |
| Blessures | **17** | API-Football `injuries` | `out` |
| Suspensions | **1** | API-Football `injuries` | `suspended` |
| Joueurs incertains | **0** | — | non inventés |
| Statuts inconnus | **0** | — | non inventés |

## Rencontres couvertes

- **Everton–Liverpool** (`espn-eng.1-401879229`, fixture `1557480`) : 8 absences, dont Tarkowski suspendu (carton rouge) et 7 blessures de Liverpool.
- **Udinese–…** (`espn-ita.1-401875031`, fixture `1550215`) : 10 blessures.

Chaque événement porte : `player_key`, `team_id` canonique, `event_type`, `status`, `start_date`, `source = API-Football`, `reliability = 0.9`, `observed_at`.

## Pourquoi les compositions sont vides

Deux appels réels à `fixtures/lineups` ont retourné `results: 0`. L'API ne publie pas de XI plusieurs heures avant le coup d'envoi. MatchIQ ne produit donc **aucune composition artificielle** et ne déduit pas un XI des statistiques passées.

## Modes du moteur

Sur les 8 décisions évaluées :

- `individual_collective` : **1** (Everton–Liverpool) ;
- `collective_only` : **3** ;
- `insufficient_data` : **4**.

Les trois modes sont donc réellement exercés. `insufficient_data` est explicite et ne fabrique pas de probabilité individuelle.

## Scripts

- `scripts/matchiq_v3_availability.py` : collecte ciblée, deux appels par rencontre, `--apply` pour écrire.
- Tâche `availability` de `scripts/matchiq_v3_automation.py` : max 2 rencontres et 4 appels par passage, toutes les 3 heures, uniquement dans les 36 heures avant le coup d'envoi.

## Limites

- Aucune composition officielle ni probable.
- Les clés joueurs sans référentiel FPL utilisent `api-football:<id>` ; elles sont traçables mais non fusionnées avec une identité canonique.
- Les absences ne sont pas encore utilisées pour modifier les probabilités : elles sont stockées et affichables, pas injectées dans le modèle.
- Quota API-Football : 100 requêtes/jour ; la tâche est plafonnée pour ne pas l'épuiser.
