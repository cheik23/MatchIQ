# MatchIQ 2.0 — Qualité des données

> **Mise à jour du 28/11/2026.** Après consolidation et import individuel :
> `historical_matches` = **30 556** (30 352 conservés + 204 résultats
> consolidés, aucune suppression), `player_match_stats` = **8 020** (7 910
> lignes FPL + 110 KickoffAPI), `players` = **2 770**, `player_ratings` = **922**
> (461 profils), `lineups` = 0, `availability_events` = 0. Provenance : chaque
> ligne porte sa source, son `observed_at` et sa `reliability`. Détail :
> `finalization-report.md` §1.
>
Source : `backend/app/v2/inventory.py` exécuté sur `backend/matchiq.sqlite3`
(2026-11-28, après migration additive). Reproductible :
`PYTHONPATH=. .venv/bin/python scripts/matchiq_v2_init.py --db backend/matchiq.sqlite3`.

## 1. Inventaire des résultats historiques

| Indicateur | Valeur |
|---|---|
| Lignes `historical_matches` | **30 352** |
| Résultats complets (deux scores) | **30 352** (100 %) |
| Résultats incomplets | 0 |
| Doublons exacts | **0** |
| Groupes de doublons potentiels | 0 |
| Groupes en conflit (scores divergents) | 0 |
| Scores invalides (négatifs/non numériques) | 0 |
| Identifiants nuls | 0 |
| Dates nulles | 0 |
| Dates valides horodatées | 30 351 |
| Dates « jour seulement » | 1 |
| Libellés de compétition distincts | 463 |
| Familles de compétition | **439** |
| Familles avec ≤ 5 matchs | **318** (72 %) |
| Saisons distinctes | 10 |
| Libellés d'équipes distincts | 3 961 |

**Précision sur « doublons ».** « Doublons exacts = 0 » porte sur des lignes
identiques champ pour champ (même libellé d'équipe, même heure, même score).
Une déduplication plus stricte — même famille, même jour, mêmes équipes **après
résolution canonique des noms**, même score — retire **132 lignes (0,43 %)** :
la même rencontre importée sous deux graphies d'équipe. Aucun groupe de scores
contradictoires (0 ligne écartée pour divergence). Le backtest travaille donc
sur 30 220 rencontres uniques, alors que la table reste à 30 352 lignes :
la déduplication est **en mémoire**, aucune ligne n'est supprimée de la base.

Répartition par source (provenance réelle) :

| Source | Lignes |
|---|---|
| `openfootball` | 15 886 |
| `openfootball-europe` | 10 366 |
| `openligadb` | 1 972 |
| `api_football` | 1 714 |
| `football-data.org` | 224 |
| `football-data.co.uk` | 190 |

Répartition chronologique : 2014 (90), 2015 (90), 2018 (1 019), 2019 (1 758),
2020 (1 537), 2021 (1 597), 2022 (1 502), 2023 (4 772), 2024 (7 282),
2025 (6 905), 2026 (3 800).

Principales familles : Portugal Primeira Liga (2 460), Eredivisie (2 396),
Süper Lig (1 852), Premier League (1 548), Serie A (1 536), La Liga (1 535),
Ligue 1 (1 468), 3. Liga (1 288), Super League grecque (1 258), Bundesliga (1 248).

**Conclusion** : la base historique est propre (0 doublon, 0 score manquant) mais
**très déséquilibrée** : 318 familles sur 439 ont cinq matchs ou moins. Un
championnat majeur dispose de 1 200 à 2 500 rencontres, une compétition
secondaire de moins de dix. Toute métrique globale non pondérée est donc
trompeuse : les rapports par compétition sont obligatoires.

## 2. Pourquoi le backtest précédent n'évaluait que 2 687 matchs

Le script `scripts/matchiq_history_audit_backtest.py` ne filtre pas par
« statistiques avancées » : il exige seulement (a) une identité d'équipe
résolue, (b) au moins 20 résultats antérieurs dans la même famille, (c) une
date valide. L'écart venait de **l'état de la base au moment du run**, pas de la
méthode :

| Run | Base | Matchs uniques | Prédictions évaluées | Familles |
|---|---|---|---|---|
| 2026-10-28 10:50 | 7 437 résultats | 7 437 | 1 437 | 9 |
| 2026-10-29 19:46 | 28 229 résultats | 28 229 | **2 687** | 20 |

Même fenêtre (2025-10-27 → 2026-10-27), même script. Le second run dispose de
20 000 résultats supplémentaires (imports openfootball/api_football) : 20
familles atteignent le seuil de 20 matchs antérieurs au lieu de 9.

Diagnostic d'éligibilité actuel (`diagnose_backtest_eligibility`, seuil 20) :

| Catégorie | Lignes |
|---|---|
| Admissibles | **28 118** (92,6 %) |
| Exclues : historique avant coup d'envoi < 20 | 2 212 |
| Exclues : identité d'équipe non résolue | 22 |
| Dont issues du dataset historique | 15 588 |
| Dont issues de fixtures API | 96 |

Aucune exclusion ne provient d'un manque de statistiques avancées : le modèle
collectif n'en a pas besoin. Les exclusions sont **structurelles** (promus,
première saison d'une compétition) et **d'identité** (22 lignes, dont 29 cas
envoyés en file de revue `entity_resolution_queue`).

## 3. Référentiel des équipes

- 3 961 libellés distincts → **6 560 équipes canoniques**, 12 161 alias.
- Consolidation par famille : Ligue 1 24 clubs, Premier League 27, Serie A 27,
  Bundesliga 25, La Liga 30 (avant : 27 / 32 / 31 / 28 / 39 — les doublons
  venaient de « Bayer 04 / Bayer », « Bologna / Bologna FC 1909 »,
  « Udinese / Udinese Calcio »).
- Règles : alias exact dans la compétition > alias global unique > nom
  canonique ; **jamais** de similarité floue. Un nom partagé par deux clubs sans
  compétition (`Nacional`, `Deportivo`) est refusé explicitement
  (`ambiguous_without_competition`).
- 29 correspondances ambiguës en file de revue, non fusionnées.

## 4. Référentiel des joueurs et couverture statistique

| Indicateur | Valeur |
|---|---|
| Joueurs connus | **2 766** |
| Avec position | 2 365 |
| Avec groupe de poste normalisé | 1 782 |
| Avec au moins une statistique de match | **137** |
| Avec statistiques de saison agrégées | 888 |
| Sans aucune statistique | **1 878 (67,9 %)** |
| Reliés à une équipe canonique | **215** |
| Lignes `player_match_stats` | 353 |
| Matchs couverts par des stats joueurs | **78** |
| Lignes avec xG | 243 |
| Lignes avec minutes | 353 |
| Ratio de couverture (joueurs avec stats match / total) | **4,95 %** |

L'audit précédent annonçait 2 519 joueurs sans statistiques sur 2 656 ; la
mesure actuelle est **1 878 sur 2 766** (2 766 car le référentiel a absorbé les
effectifs FPL). La différence s'explique par le dénominateur, pas par un
remplissage : aucun profil n'a été créé.

## 5. Provenance, fraîcheur, vérification

- `data_sources` : 6 sources déclarées avec type, fiabilité, licence et statut
  manuel.
- `player_match_stats.observed_at` : date de récupération (colonne additive).
- `availability_events.observed_at` : **filtre anti-fuite** — une absence n'est
  prise en compte que si elle est connue avant le coup d'envoi.
- `fixtures` : `status`, `home_score`, `away_score`, `kickoff_utc`.
- `match_analysis_context.coverage_json` : ce que le contexte savait vraiment
  (résultats, joueurs, compositions, disponibilités, cotes).

Manquent dans les sources actuelles : compositions officielles, minutes par
match à grande échelle, blessures/suspensions, cotes historiques. Ces absences
sont exposées, pas comblées.

## 6. Problèmes connus non corrigés

1. **Fragmentation de familles** : certains libellés régionaux
   (`Amérique du Sud · Argentine …`) produisent une famille distincte de
   `argentina primera division`, d'où deux équipes canoniques pour un même club.
   Ces lignes restent séparées (pas de fusion inter-familles) ; le backtest les
   exclut faute d'historique.
2. **Backfill `fixtures` partiel** : 33 060 lignes insérées, mais certaines
   familles sont sous-représentées (collisions de la clé naturelle
   compétition/domicile/extérieur/jour). Le moteur ne dépend plus de cette
   table : `TeamIntelligence.load_results` retombe sur `historical_matches`
   résolu par le référentiel dès que `fixtures` couvre moins de 20 rencontres.
3. **Une date sans heure** (1 ligne) : exclue des fenêtres horaires strictes.
