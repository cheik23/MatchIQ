# Validation de l'ordonnanceur — MatchIQ 3.2

## Environnement détecté

- WSL Ubuntu, utilisateur `leanc`, fuseau système **UTC**.
- Démon cron actif : `/usr/sbin/cron`, PID 242.
- Aucun crontab utilisateur avant 3.2.
- `crontab` disponible : `/usr/bin/crontab`.

## Installation réelle

Fichier versionnable : `scripts/matchiq_v3_crontab.txt`.

```cron
SHELL=/bin/bash
PATH=/home/leanc/MatchIQ/.venv/bin:/usr/local/bin:/usr/bin:/bin
30 5 * * *  ... --task fixtures --apply
0 6 * * *   ... --task results --apply
0 7 * * *   ... --task standings --apply
15 */6 * * * ... --task odds --apply
45 */3 * * * ... --task availability --apply
30 4 * * 1  ... --task links
```

Installation : `crontab scripts/matchiq_v3_crontab.txt`, puis `crontab -l` a affiché les six lignes.

## Preuve d'exécution

Une ligne de sonde `* * * * *` a été ajoutée temporairement, puis retirée. Le passage réel a produit :

- `started_at = 2026-11-29T06:55:01.430799+00:00` ;
- `finished_at = 2026-11-29T06:55:15.849619+00:00` ;
- rapport `reports/matchiq_v3_recovery/automation-links-20261129T065501Z.json` ;
- `player_links` : 7 980 confirmées, 20 probables, 20 non résolues.

La sonde a été supprimée ; le crontab final ne contient que les six tâches prévues.

## Fréquences et quotas

| Tâche | Fréquence | Source | Quota / protection |
|---|---|---|---|
| `fixtures` | quotidien 05:30 | ESPN, football-data.org, OpenFootball | fenêtre 30 jours, dédoublonnage |
| `results` | quotidien 06:00 | football-data.org, ESPN | snapshot régénéré seulement s'il est périmé |
| `standings` | quotidien 07:00 | football-data.org | 5 requêtes |
| `odds` | toutes les 6 h | API-Football | plafond local 5/match |
| `availability` | toutes les 3 h | API-Football | 2 matchs/run, 2 appels/match |
| `links` | lundi 04:30 | base locale | aucun réseau |

## Verrous et reprises

- Verrou par tâche dans `.matchiq-locks/<task>.lock` : `O_CREAT | O_EXCL`, expiration après 6 h.
- Une tâche déjà verrouillée écrit `{"status":"locked"}` et ne double pas les appels.
- Rapport JSON horodaté dans `reports/matchiq_v3_recovery/automation-<task>-<timestamp>.json`.
- Sortie cron ajoutée à `reports/matchiq_v3_recovery/cron.log`.
- Les erreurs sont capturées par tâche ; une tâche indépendante n'annule pas les autres.

## Limites

- Le serveur WSL doit rester démarré pour que cron s'exécute ; ce n'est pas un service distant.
- Aucune observation sur 24 h complètes : la validation porte sur l'installation et un passage réel, pas sur une semaine de production.
- Les compositions restent vides tant que l'API ne publie pas de XI.
- Le quota API-Football reste la contrainte principale : 100 requêtes/jour.
