# Calendrier actuel — MatchIQ 3.1

## Résultat

| Indicateur | Avant 3.1 | Après 3.1 |
|---|---:|---:|
| Fixtures futures recensées | 153 | **1 142** à 05:46 UTC ; **1 140** à 06:10 UTC |
| Dernière échéance | 30 novembre 2026 | **28 décembre 2026** |
| Source principale | mélange | ESPN 747, football-data.org 323, OpenLigaDB 55, OpenFootball 17 |

La fenêtre collectée est **29 novembre → 28 décembre 2026** (30 jours), la limite maximale du pipeline `collect_upcoming` existant. Le calendrier n'a pas été étendu à 60 jours : le module plafonne `days_ahead` à 30.

## Collecte

| Source | Enregistrements | Statut |
|---|---:|---|
| ESPN | 969 | succès, 38 compétitions, 0 échec |
| football-data.org | 343 | succès |
| OpenFootball | 153 | succès, 6 compétitions, 9 fichiers |
| **Total** | **1 465** | |

Le plan final contient **1 109 groupes** :

- **990 créations** de fixtures ;
- **119 enrichissements** de fixtures existantes ;
- **3 lignes ambiguës** écartées (doublons ESPN + OpenLigaDB sur Freiburg–Leipzig et Real Sociedad–Séville).

Application : **990 matchs insérés**, **1 345 liens fournisseurs**, **10 726 observations**, **18 conflits** de doublons. Sauvegarde : `.matchiq-backups/matchiq_pre_reconciliation_20261129_054336_943048.sqlite3`.

## Contrôles de cohérence

- Aucune rencontre passée n'est présentée comme future : la requête « futur » utilise l'horodatage UTC courant.
- Les 153 fixtures OpenFootball sans heure publiée ont été ignorées ; aucune heure n'a été inventée.
- Les rencontres sans score ne sont pas considérées comme terminées.
- Les affichages doivent convertir en `Europe/Paris` ; les stockages restent en UTC.

## Répartition des 1 142 fixtures futures

| Date | Nombre |
|---|---:|
| 29 novembre 2026 | 174 |
| 30 novembre 2026 | 14 |
| 1er décembre 2026 | 28 |
| 2 décembre 2026 | 35 |
| 3 décembre 2026 | 35 |
| 4 décembre 2026 | 29 |
| 5 décembre 2026 | 108 |
| 6 décembre 2026 | 80 |
| 7 décembre 2026 | 15 |
| 8 décembre 2026 | 26 |
| 9 décembre 2026 | 27 |
| 10 décembre 2026 | 37 |

Le reste couvre jusqu'au 28 décembre 2026.

## Limites

- Horizon de 30 jours, pas 60 : contrainte du pipeline existant.
- API-Football n'a pas été utilisé pour le calendrier : le forfait gratuit ne couvrait que le 28–30 novembre.
- Trois doublons de fixtures existants n'ont pas été enrichis pour éviter de choisir arbitrairement un maître.
- 18 conflits ouverts subsistent, liés à des liens de sources divergents.
