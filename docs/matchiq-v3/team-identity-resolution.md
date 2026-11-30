# Résolution des identités — MatchIQ 3.1

## Inventaire

- **55 groupes** de doublons d'identité historiques.
- **50 groupes** avec un score identique.
- **5 groupes** avec des scores divergents.
- **29 entrées** dans `entity_resolution_queue` au départ.

## Décision par groupe

| Statut | Groupes | Traitement |
|---|---:|---|
| `duplicate_same_score` | **50** | Un identifiant canonique est désigné ; les autres restent conservés comme doublons. |
| `conflict_score_isolated` | **5** | Aucun canonique choisi ; groupe exclu des agrégations automatiques. |

La table additive `matchiq_fixture_identity_resolution` contient les 55 groupes, leurs membres, les scores observés, les sources et le canonique éventuel. Aucune ligne de `historical_matches` n'a été supprimée.

## Les cinq conflits de score (isolés)

| Compétition | Date | Domicile | Extérieur | Scores |
|---|---|---|---|---|
| Italie Serie A | 2026-10-29 | Frosinone | Lecce | API-Football 5-1 / ESPN 3-0 |
| Arabie saoudite Pro League | 2026-10-29 | Al-Nassr | Al Kholood | API-Football 5-3 / ESPN 2-2 |
| Suède Allsvenskan | 2026-10-29 | Kalmar FF | GAIS | API-Football 0-1 / ESPN 0-0 |
| Suède Allsvenskan | 2026-10-29 | Örgryte IS | Mjällby AIF | API-Football 1-2 / ESPN 1-1 |
| Brésil Serie A | 2026-10-26 | Flamengo | Atlético-MG | ESPN 1-1 / API-Football 3-2 |

Ces cinq groupes restent hors de toute moyenne, calibration ou classement tant qu'une preuve officielle vidéo/feuille de match n'est pas disponible.

## File d'entités

| Statut | Entrées |
|---|---:|
| Résolues sur preuve | **14** |
| Distinctes (deux clubs différents) | 11 |
| Membres d'équipe rattachés à un identifiant unique | 3 |
| Restant ouvertes | **15** |

Les 15 entrées ouvertes sont des libellés d'équipes de membership pour lesquels aucun identifiant unique n'a été prouvé (Arsenal, Chelsea, Liverpool, etc.). Elles ne sont pas fusionnées par ressemblance de nom.

## Doublons de fixtures

- 181 fixtures passées sans score sont classées `duplicate_fixture`.
- 55 lignes excédentaires dans l'historique (une par groupe).
- Les doublons exacts ne sont pas supprimés : la base conserve la provenance et le canonique.

## Limites

- Aucun identifiant officiel de match n'est disponible pour les 5 conflits.
- 15 entrées de file restent sans preuve d'alias.
- Les doublons de fixtures ne sont pas encore fusionnés dans `matches` ; ils sont seulement documentés.
