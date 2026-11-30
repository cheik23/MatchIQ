# MatchIQ 3.0 — couverture des fournisseurs

Date : 2026-11-29. Aucun fournisseur payant n'a été souscrit, aucune clé
payante n'a été utilisée, aucun quota n'a été contourné. Les volumes ci-dessous
sont ceux de la base locale (`reports/matchiq_v3_p0/inventory.json`).

## 1. Sources réellement utilisées

| Source | Nature | Conditions / limites connues | Données présentes | Volume mesuré | Décision |
|---|---|---|---|---:|---|
| **OpenFootball** (`football.json`) | résultats et calendriers | jeu de données public **CC0** (domaine public), aucune clé | résultats historiques, fixtures | 15 886 résultats | KEEP |
| **OpenFootball Europe** | résultats européens | même dépôt public CC0 | résultats historiques | 10 366 résultats | KEEP |
| **OpenLigaDB** | résultats allemands | données ouvertes, sans clé | résultats historiques | 1 972 résultats | KEEP |
| **API-Football** | résultats, cotes | **tier existant**, quota limité ; aucune nouvelle dépense | résultats, 9 instantanés de cotes | 1 714 résultats + 9 cotes | KEEP, quota surveillé |
| **football-data.org** | résultats | **tier existant** ; fenêtre limitée | résultats | 224 résultats | KEEP |
| **football-data.co.uk** | résultats | fichiers CSV publics ; conditions de redistribution non revérifiées en P0 | résultats | 190 résultats | KEEP pour usage local |
| **ESPN** | résultats | endpoints publics non contractuels, sans SLA ; usage local | résultats consolidés | 173 résultats | KEEP avec prudence |
| **FPL** (`fantasy.premierleague.com/api`) | statistiques joueurs par match | flux public officiel, sans clé ; usage local, pas de redistribution | minutes, buts, passes, tirs, tacles, récupérations, arrêts, cartons, bonus, BPS | 7 910 lignes / 674 joueurs | KEEP |
| **KickoffAPI** | compositions et statistiques | tier existant ; 110 lignes, **0 minute exploitable** | statistiques KickoffAPI | 110 lignes / 108 joueurs | KEEP, données non concluantes |
| **StrikerAPI** | statistiques | budget existant ; 8 appels enregistrés | cache, budget | 4 lignes de cache | KEEP, non utilisé pour le backtest |
| **StatsBomb Open Data** | événements et compositions | données ouvertes, saisons anciennes | adaptateur présent ; **aucune ligne StatsBomb dans les tables de statistiques actuelles** | 0 ligne de stats | KEEP comme source historique, hors fenêtre 2025-2026 |
| **Open Matchday** | calendriers | conditions d'utilisation **non vérifiées** | aucune | 0 | **NON INTÉGRÉE** : ne pas intégrer sans vérification des droits |

## 2. Sources écartées ou non utilisées

| Source | Raison |
|---|---|
| API-Football paid plans, StrikerAPI paid tiers | budget 0 € ; aucune souscription |
| Fournisseurs de cotes premium | pas de clé, pas de paiement |
| Réseaux sociaux, sites de pronostics | aucune base légale vérifiée, aucune valeur de données |
| Open Matchday | conditions non examinées ; aucune intégration |
| StatsBomb pour la saison en cours | les données ouvertes disponibles sont historiques et hors fenêtre de backtest |

## 3. Couverture par compétition cible

| Compétition | Résultats | Saison 2026/27 | Statut |
|---|---:|---:|---|
| Premier League | 1 554 | 34 | couverte |
| Championship | 48 | 48 | insuffisante |
| Ligue 1 | 1 479 | 30 | couverte |
| Ligue 2 | 426 | 4 | couverte, saison partielle |
| La Liga | 1 544 | 34 | couverte |
| Segunda División | 592 | 8 | couverte, saison partielle |
| Serie A | 1 552 | 42 | couverte |
| Serie B | 709 | 13 | couverte |
| Bundesliga | 1 253 | 29 | couverte |
| 2. Bundesliga | 1 024 | 7 | couverte |
| Eredivisie | 2 400 | 27 | couverte |
| Primeira Liga | 2 462 | 14 | couverte |
| Premiership (Écosse) | 1 104 | 10 | couverte |
| UEFA Champions League | 36 | 36 | insuffisante |
| UEFA Europa League | 0 | 0 | absente |
| UEFA Conference League | 0 | 0 | absente |

Les compétitions « couvertes » ont un historique exploitable, mais **aucune**
n'a une saison 2026/27 complète au 29/11/2026. Les matchs de novembre manquent
massivement (voir `current-data-freshness.md`).

## 4. Hiérarchie par catégorie

| Catégorie | Source prioritaire | Règle |
|---|---|---|
| Identité d'équipe | référentiel interne + alias contextuels | un alias global n'est accepté que s'il est unique ; les homonymes sont refusés |
| Résultat | source la plus fiable disponible, score final uniquement | jamais de score de mi-temps ; conservation des conflits |
| Statistique joueur | FPL pour la Premier League | aucune statistique inventée ; champ absent = absent |
| Composition | source explicitement vérifiable | **aucune source disponible** ; ne jamais présenter un XI probable comme confirmé |
| Blessure / suspension | source officielle datée | **aucune source disponible** |
| Cote | bookmaker + marché + horodatage | pas de cote sans date ; fraîcheur 6 h (cache) / 72 h (manuel) |
| Classement | classement officiel publié | **aucun classement officiel stocké** ; le classement calculé est étiqueté comme tel |

## 5. Réconciliation multi-sources

| Contrôle | Résultat mesuré |
|---|---:|
| Conflits de match enregistrés | 12 |
| Groupes d'identité en doublon | 55 |
| · dont scores divergents | 5 |
| Entités en file de résolution | 29 |
| Correspondances de fixtures (`fixture_sources`) | 33 060 |

Règles appliquées :

- une ligne historique n'est jamais écrasée par une autre source ;
- un score divergent crée une ligne de conflit, il ne remplace pas l'original ;
- les libellés d'équipe sont normalisés **dans le contexte de la compétition** ;
- un doublon n'est pas supprimé tant qu'une règle de réconciliation n'est pas
  documentée et sauvegardée.

## 6. Ce que la couverture ne permet pas

1. **Aucune comparaison avec le marché** : 7 instantanés de cotes exploitables,
   tous du 27–29/10/2026, et 0 cote sur un match futur.
2. **Aucune composition confirmée** : `lineups = 0`.
3. **Aucune absence documentée** : `availability_events = 0`.
4. **Aucun classement officiel** : `matchiq_sportapi_standings = 0`.
5. **Statistiques joueurs limitées** : Premier League très majoritaire
   (7 910 lignes), Championship (40) et League Two (70) marginaux.
6. **xG/xA limités au flux FPL** : 7 910 lignes et 674 joueurs, aucun xG pour KickoffAPI ni pour les autres compétitions.
7. **Ancienneté des résultats** : 27 jours ; 2 873 fixtures passées sans score.
