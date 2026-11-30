# MatchIQ 3.0 — automatisation et actualisation

Date : 2026-11-29. Périmètre : ce qui existe réellement dans
`backend/app/v2/refresh.py`, son état mesuré, et ce qui manque.

## 1. Tâches existantes

| Tâche | Ce qu'elle fait réellement | Intervalle minimal | Appel réseau | Idempotente |
|---|---|---|---:|---|
| `results` | copie dans `historical_matches` les scores déjà présents dans `matches` | 6 h | **non** | oui |
| `player_stats` | met à jour les statistiques par rencontre depuis le flux public FPL (cache disque) | 12 h | oui (FPL) | oui |
| `player_profiles` | recalcule et persiste `player_ratings` | 12 h | non | oui |
| `staleness` | calcule l'âge des données, en lecture seule | — | non | oui |

Le job `results` **ne rafraîchit pas** les résultats depuis un fournisseur : il
ne peut consolider que ce que `matches` contient déjà. C'est la cause directe du
trou de novembre (voir `current-data-freshness.md`).

## 2. Mécanismes de sécurité

| Mécanisme | Implémentation | Preuve |
|---|---|---|
| Verrou d'exécution | `refresh:lock`, expiration 45 min | `test_concurrent_run_is_refused_by_lock` |
| Idempotence | clé (compétition, jour, équipes) + identifiant déterministe | `test_results_consolidation_is_idempotent_and_keeps_finished_only` |
| Dry-run | aucune écriture, aucun appel réseau | `test_dry_run_writes_nothing` |
| Fraîcheur | `JOB_MIN_INTERVAL_HOURS`, tâche sautée si fraîche | `test_fresh_data_is_skipped_and_stale_data_is_refreshed` |
| Erreur isolée | une tâche en erreur n'interrompt pas les autres | `run_refresh` |
| Journal d'état | `player_sync_state`, `matchiq_source_sync_status` | lignes réelles |
| Réparation d'identifiants | `backfill_history_ids` au début de `results` | `test_legacy_null_ids_are_repaired_without_duplication` |

## 3. État mesuré au 29/11/2026

| Job | Dernier succès | Statut | Message |
|---|---|---|---|
| `results` | 2026-11-28 22:51 UTC | success | 204 résultats consolidés, 213 déjà présents |
| `player_profiles` | 2026-11-28 22:54 UTC | success | 461 profils persistés sur 782 joueurs |
| `player_stats` | 2026-11-28 22:29 UTC (via `observed_at`) | success | 7 910 lignes FPL, 674 joueurs |

Aucun ordonnanceur n'est embarqué : les jobs sont lancés par CLI ou par
`POST /api/v2/refresh/run`. Aucun appel réseau n'est effectué à l'ouverture
d'une page ; `GET /api/v2/refresh/status` est en lecture seule.

## 4. Ce qui manque

| Besoin | État | Conséquence |
|---|---|---|
| Rafraîchir les résultats depuis un fournisseur | absent | 2 873 fixtures passées sans score |
| Étendre le calendrier | absent | 153 matchs futurs seulement, jusqu'au 30/11 |
| Rafraîchir les cotes | absent | 0 cote future |
| Rafraîchir les compositions | absent | `lineups = 0` |
| Rafraîchir les absences | absent | `availability_events = 0` |
| Rafraîchir les classements officiels | absent | `matchiq_sportapi_standings = 0` |
| Ordonnanceur (cron/worker) | absent | dépend d'un lancement manuel |
| Alertes de retard | partiel (`staleness`) | pas de notification |
| Déduplication automatique | absent (volontaire) | 55 doublons documentés |

## 5. Commandes

```bash
# état de fraîcheur (lecture seule)
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --status

# exécution explicite de tous les jobs
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --job all

# simulation sans écriture
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --job results --dry-run
```

## 6. Règles tenues

- aucun appel réseau à l'ouverture d'une page ;
- aucun quota contourné ;
- aucune donnée existante écrasée ;
- un échec est consigné, pas masqué ;
- une ligne historique n'est jamais supprimée par un job.

## 7. Prochaine étape (P2, non exécutée)

1. Ajouter un job `results_remote` utilisant les fournisseurs déjà branchés.
2. Ajouter un job `fixtures` avec horizon 30–45 jours.
3. Ajouter un job `odds` limité aux matchs futurs et horodaté.
4. Brancher un ordonnanceur externe (cron système), sans worker intégré.
5. Ajouter une alerte lorsque `results` dépasse 24 h ou que le calendrier
   n'a plus de match futur.
