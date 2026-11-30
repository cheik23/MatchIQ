# Automatisation du suivi — MatchIQ 3.1

## Lanceur unique

`scripts/matchiq_v3_automation.py` exécute une tâche à la fois, avec :

- **verrou** `.matchiq-locks/<task>.lock` (un processus par tâche, verrou expiré après 6 h) ;
- **rapport JSON** dans `reports/matchiq_v3_recovery/automation-<task>-<horodatage>.json` ;
- **erreurs isolées** : une tâche en échec n'empêche pas les autres ;
- **aucun réseau sans `--apply`** ;
- **contrôle de fraîcheur** pour les résultats (instantané de plus de 24 h = `stale`).

## Tâches et fréquences recommandées

| Tâche | Fréquence | Sources | Quota / précaution |
|---|---|---|---|
| `results` | quotidien 06:00 UTC | football-data.org, ESPN | 10 req/min football-data ; instantané < 24 h |
| `fixtures` | quotidien 05:30 UTC | ESPN, football-data.org, OpenFootball | 30 jours, 3 sources |
| `standings` | quotidien 07:00 UTC | football-data.org | 5 requêtes (PL/SA/PD/BL1/FL1) |
| `odds` | toutes les 6 h, J-14 → J-1 | API-Football | 100/j, 10/min, plafond 5/match |
| `links` | hebdomadaire | base locale | aucun appel réseau |

## Exécution mesurée

`--task links` exécuté le 29 novembre 2026 à 05:56 UTC :

- 0 nouveau lien de fixture (déjà rétro-remplis) ;
- 8 020 statistiques réexaminées ;
- 1 402 confirmées, 621 probables, 5 997 non résolues ;
- 55 groupes d'identité, 50 doublons, 5 conflits ;
- rapport : `reports/matchiq_v3_recovery/automation-links-20261129T055659Z.json`.

## Ce qui existe déjà

`backend/app/v2/refresh.py` expose `run_refresh` avec des jobs locaux, dont `results`. Ce job **ne fait aucun appel réseau** : il recopie les scores déjà présents dans `matches`. Il ne remplace donc pas la récupération 3.1.

Les collectes réseau restent explicites :

- `scripts.matchiq_v3_recover --fetch` pour les résultats ;
- `scripts.matchiq_v3_automation --task fixtures --apply` pour le calendrier ;
- `scripts.matchiq_v3_automation --task standings --apply` pour les classements ;
- `scripts.matchiq_v3_automation --task odds --apply` pour les cotes.

## Planification externe (non installée)

Le lanceur est compatible avec cron ou le Planificateur de tâches Windows. Exemple à installer par l'exploitant, pas par cette mission :

```cron
30 5 * * * cd /home/leanc/MatchIQ && PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task fixtures --apply
0 6 * * * cd /home/leanc/MatchIQ && PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task results --apply
0 7 * * * cd /home/leanc/MatchIQ && PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task standings --apply
15 */6 * * * cd /home/leanc/MatchIQ && PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task odds --apply
```

## Limites

- Aucun démon ni ordonnanceur n'a été installé : la planification reste à la charge de l'exploitant.
- Le lanceur n'exécute pas plusieurs tâches en parallèle ; c'est volontaire pour préserver SQLite et les quotas.
- Les appels API-Football de cotes ne sont pas tous comptés dans le fichier d'usage du fournisseur de résultats ; le plafond local du script reste la protection.
- Les tâches `fixtures` et `results` écrivent avec sauvegarde, mais ne sont pas encore supervisées par un tableau de bord.
