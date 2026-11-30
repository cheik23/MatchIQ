# MatchIQ 2.0 — Rapport de finalisation opérationnelle

Date : 2026-11-28. Base : `backend/matchiq.sqlite3` (locale, aucune base distante,
aucun déploiement, aucune dépense).

Ce rapport remplace les conclusions provisoires des documents précédents : il ne
décrit que ce qui a été **exécuté et mesuré** pendant cette phase. Les chiffres
proviennent des fichiers cités (`reports/…/summary.json`, base SQLite), pas
d'une estimation.

## 0. Résumé exécutif

| Question de la mission | Réponse mesurée |
|---|---|
| Volume réel de statistiques individuelles | **8 020 lignes** `player_match_stats`, dont **7 910** importées du flux public FPL pour **674 joueurs** |
| Joueurs avec statistiques | **782** (674 FPL + 108 KickoffAPI) sur 2 770 profils |
| Lignes rattachées à une rencontre connue | **4 027** / 8 020 (50,2 %) |
| Matchs avec assez de joueurs évaluables (≥ 11 par équipe) | **31 / 31** rencontres de Premier League dont les deux équipes ont un effectif suivi (fenêtre 150 j) ; **20 / 1 341** matchs du backtest toutes compétitions |
| Matchs analysés en mode fusionné | **20** (`individual_collective`) sur 1 341 évalués |
| Matchs en mode collectif seul | **1 321** (`collective_only`) |
| Effet réel des variables individuelles | **9 matchs** ajustés, Δ moyen 0,0267, décalage max de probabilité **2,35 pt** |
| Comparaison des modèles (même échantillon) | ancien 50,34 % · collectif 52,27 % · fusionné 52,27 % (Brier 0,6167 / 0,5933 / 0,5933) |
| Tests | **481 réussis, 0 échec** (13,6 s) |
| Prédiction live créable et réglable | **oui, prouvé par test automatisé** + 12 lignes réelles en journal (2 matchs) |
| Actualisation | 3 tâches idempotentes, verrou, fraîcheur, +204 résultats consolidés |

## 1. Données individuelles réelles (priorité 1)

### 1.1 Sources examinées

| Source | Nature | Statut dans cette phase |
|---|---|---|
| **FPL public** (`fantasy.premierleague.com/api`) | stats **par joueur et par match** (minutes, titularisations, buts, passes, xG, xA, arrêts, cartons) | **utilisée** : sans clé, sans compte, gratuite |
| StatsBomb open data (dépôt `hudl/open-data`) | événements + compositions, saisons 2015–2024 | accessible (HTTP 200) mais **non exploitée** : ses saisons sont hors de la fenêtre de backtest 2025-2026 ; les événements existent pourtant (1019 + 1758 matchs 2018-2020 déjà en base) |
| KickoffAPI | compositions/statistiques | déjà branchée : 110 lignes, **0 minute exploitable** sur 31/10/2026 |
| API-Football / StrikerAPI | statistiques | **non utilisées** : quotas payants ou budget consommable, interdits par la mission |
| openfootball, football-data.org/co.uk, openligadb, ESPN | résultats uniquement | aucune statistique joueur |

Aucun service payant n'a été souscrit, aucune restriction d'accès contournée.

### 1.2 Import réalisé

`scripts/matchiq_v2_player_import.py` :

- `bootstrap-static` + `fixtures` + `element-summary/{id}` pour **674 joueurs** ;
- **674 requêtes** distantes, cache disque `backend/.cache/fpl/` avec TTL ;
- **7 910 lignes** de match écrites (une par joueur et par rencontre), en plus
  des 110 lignes KickoffAPI existantes ;
- **4 027 lignes rattachées** à une rencontre de la base (`fixture_key`) ;
  **3 883 non rattachées** : ce sont des rencontres 2026/27 absentes de
  `historical_matches` (la base s'arrête au 31/10/2026 sur cette compétition) —
  elles restent importées et exploitables pour les profils, sans rattachement ;
- provenance enregistrée : ligne `data_sources` (`fpl`, fiabilité 0,9, mention
  de licence), `ingestion_runs`, `player_sync_runs`, `observed_at` +
  `reliability` sur chaque ligne.

### 1.3 Normalisation et déduplication

- 674 joueurs reliés à une équipe canonique (`england-premier-league:<club>`) :
  **20 / 20** clubs résolus. Deux alias ont été ajoutés avec preuve explicite
  (« Newcastle » et « Nott'm Forest », libellés officiels FPL) ; la résolution
  refuse désormais un alias global appartenant à une **autre** compétition
  (auparavant « Newcastle » renvoyait l'équipe de League Cup).
- Postes : les libellés FPL (`Forward`, `Defender`…) n'étaient pas reconnus
  (`Forward` → aucun groupe). 530 fiches ont été corrigées ; les attaquants
  passent de **6 à 536**.
- Déduplication : clé primaire `(source, fixture_external_id, player_key)` et
  `ON CONFLICT DO UPDATE` — aucun doublon possible ; les 7 910 lignes
  correspondent à 7 910 couples (match, joueur) distincts.

### 1.4 Rapport de couverture

`reports/matchiq_v2_player_coverage_20261129_000158/` (`coverage.json`,
`coverage.md`) : volumes par source, par compétition et saison, par équipe, par
joueur, et préparation à la fusion.

| Indicateur | Valeur |
|---|---|
| Joueurs avec xG | 674 |
| Joueurs sans aucune statistique | 1 881 |
| Équipes avec ≥ 11 joueurs évaluables | **20 / 20** |
| Rencontres récentes avec ≥ 11 joueurs évaluables des deux côtés | **31 / 31** (100 %) dans la fenêtre où les deux clubs ont un effectif suivi |

## 2. Intelligence individuelle opérationnelle (priorité 2)

`backend/app/v2/player_intelligence.py` (version `player-v2.1`) produit, pour
chaque joueur et à chaque date :

| Indicateur | Méthode |
|---|---|
| Forme 3 / 5 / 10 matchs et saison | fenêtres glissantes sur les rencontres antérieures à la date |
| Minutes et titularisations | `minutes`, `starts` FPL ; taux de titularisation = titulaires / matchs joués |
| Statistiques offensives | buts, passes, xG, xA, tirs, tirs cadrés, passes clés **par 90** |
| Statistiques défensives | tacles, interceptions, duels gagnés, arrêts, clean sheets, buts encaissés **par 90** |
| Évaluation adaptée au poste | percentile 0-100 de la contribution brute dans le groupe de poste, **mesuré** sur la base ; publié seulement si fiabilité ≥ 0,40 |
| Régularité | écart-type de la contribution par 90, stabilité du temps de jeu, taux d'apparition |
| Niveau des adversaires | points/match de l'adversaire avant la rencontre, moyenne des 5 derniers matchs rattachés |
| Fiabilité / incertitude | lissage bayésien par poste (9 à 15 matchs) : `reliability = n90 / (n90 + k)`, `uncertainty = (1 − reliability) × prior` |

Profils persistés : **461 joueurs** (922 lignes `player_ratings`, un passage à
deux dates), répartis en 53 attaquants, 322 défenseurs, 52 gardiens,
442 milieux (53 sans poste connu).

Exemple réel (Everton, `as_of` = 2026-11-01) : 25 joueurs évalués, XI probable
de 1,965 buts/90 de contribution cumulée, fiabilité moyenne 0,35, Jordan
Pickford 810 min, Iliman Ndiaye 0,43 but/90.

Limites assumées : la défense n'est lue qu'en volume (tacles, interceptions) ;
aucune blessure n'est disponible (`availability_events = 0`) ; aucun
rassemblement officiel avant match (`lineups = 0`).

## 3. Fusion individuelle / collective (priorité 3)

`backend/app/v2/unified_context.py` (version `fusion-v2.1`) applique la
décomposition demandée :

```
niveau  = forces collectives (buts déjà inclus dans l'estimation)
écart   = qualité(XI probable) − qualité(XI de référence)
```

- **XI de référence** : les 11 joueurs aux minutes de saison les plus élevées.
- **XI probable** : les 11 joueurs aux minutes attendues les plus élevées
  (minutes récentes × probabilité de titularisation × disponibilité).
- `Δ brut = (capacité probable − capacité référence) / capacité référence`,
  borné à ±0,35 puis **multiplié par la fiabilité moyenne** de l'échantillon.
- **XI identique ⇒ Δ exactement 0** (cas forcé, pas un arrondi) : la fusion est
  alors `active: false`, motif `xi_identical_to_reference`.
- Aucune pénalité arbitraire : un joueur absent sort du XI parce que ses minutes
  attendues tombent à 0 ; l'écart est la différence de contribution mesurée
  avec son remplaçant, ou la perte de qualité connue si le remplaçant n'a
  aucune donnée (slot signalé).
- Trois modes explicites : `individual_collective` (≥ 11 joueurs évaluables par
  équipe, fiabilité moyenne ≥ 0,20, ≥ 20 résultats), `collective_only`,
  `insufficient_data`. L'API renvoie `mode`, `fusion.active`, `fusion.reason`,
  les deux XI et les changements.

Vérification réelle (Everton–Liverpool, 29/11/2026) : mode
`individual_collective`, 2 changements par rapport au XI de référence,
Δ domicile −0,0150, Δ extérieur −0,0055, λ 1,10 – 1,57, fusion active.

Compositions confirmées et absences : le code les prend en charge
(`lineups` avec `status='confirmed'`, `availability_events`), mais **aucune
donnée de ce type n'existe** dans la base : ces chemins restent donc inactifs et
sont testés sur données synthétiques uniquement (`test_absence_reduces_expected_goals`,
`test_absence_known_after_kickoff_is_ignored`).

## 4. Backtest (priorité 4)

`scripts/matchiq_v2_backtest.py`, run `reports/matchiq_v2_backtest_20261128_235047/`.

Fenêtre 2025-10-31 → 2026-10-31, 5 grands championnats, forces réestimées par
famille et par mois, profils joueurs figés au premier jour du mois (donc jamais
postérieurs au match).

### 4.1 Comparaison sur le même échantillon (1 341 matchs)

| Modèle | Accuracy | Brier | Log loss |
|---|---|---|---|
| Ancien moteur (sans contexte) | 50,34 % | 0,6167 | 1,0298 |
| Nouveau collectif | **52,27 %** | **0,5933** | **0,9951** |
| Nouveau fusionné | 52,27 % | 0,5933 | 0,9951 |
| Référence naïve | 43,48 % | 0,6491 | 1,0730 |

### 4.2 Par mode (échantillons disjoints, annoncés comme tels)

| Mode | n | Ancien | Collectif | Fusionné |
|---|---|---|---|---|
| `individual_collective` | 20 | 45,00 % / 0,6136 | 60,00 % / **0,5862** | 60,00 % / 0,5891 |
| `collective_only` | 1 321 | 50,42 % / 0,6168 | 52,16 % / 0,5934 | 52,16 % / 0,5934 |

**La fusion n'est pas démontrée meilleure** : sur les 20 matchs où elle
s'active, elle dégrade légèrement le Brier (0,5891 vs 0,5862) et le log loss
(0,9856 vs 0,9820) par rapport au même modèle sans ajustement individuel.
L'écart est de 0,003 sur 20 matchs : aucune conclusion statistique n'est tirée.

### 4.3 Par compétition (modèle fusionné)

| Compétition | n | Accuracy | Brier | Réf. |
|---|---|---|---|---|
| Serie A | 302 | 55,30 % | 0,5822 | 41,06 % |
| La Liga | 274 | 54,38 % | 0,5767 | 50,00 % |
| Bundesliga | 238 | 52,94 % | 0,5809 | 43,28 % |
| Ligue 1 | 229 | 51,53 % | 0,6044 | 43,23 % |
| Premier League | 298 | 47,32 % | 0,6212 | 40,27 % |

### 4.4 Par période

| Période | n | Fusionné | Ancien |
|---|---|---|---|
| 2025/26 T4 (oct.–déc. 2025) | 321 | 55,76 % / 0,5808 | 55,45 % / 0,6013 |
| 2025/26 T1 (janv.–mars 2026) | 553 | 51,36 % / 0,5936 | 48,64 % / 0,6266 |
| 2025/26 T2 (avr.–juin 2026) | 366 | 49,18 % / 0,6106 | 48,63 % / 0,6162 |
| 2026/27 T4 (oct. 2026) | 101 | 57,43 % / 0,5684 | 49,50 % / 0,6139 |

### 4.5 Marchés et calibration

| Marché | n | Accuracy | Brier |
|---|---|---|---|
| Plus de 2,5 buts | 1 341 | 56,52 % | 0,2483 |
| Les deux équipes marquent | 1 341 | 56,60 % | 0,2480 |

Calibration 1N2 (choix de probabilité maximale) : 495 prédictions 40–50 %
→ 45,05 % observé ; 356 à 50–60 % → 53,93 % ; 218 à 60–70 % → 65,14 % ;
70–80 % (70 cas) → 77,14 %. Les tranches extrêmes (21 + 1 cas) ne portent
aucune conclusion.

### 4.6 Fuites et exclusions

| Contrôle | Résultat |
|---|---|
| Résultats postérieurs au coup d'envoi utilisés | **0** |
| `as_of` différent du coup d'envoi | **0** |
| Profil joueur calculé après le coup d'envoi | **0** |

Exclusions : **86** `insufficient_history` (moins de 20 résultats antérieurs
dans la famille) et **2** `identity_unresolved`. Les exemples sont listés dans
`summary.json › skipped_examples` : ce sont des rencontres de début de saison
2025/26 ou de compétitions nouvellement importées (Levante–Celta avec 10
résultats antérieurs, etc.) ; les 2 identités non résolues sont des libellés
d'équipe absents du référentiel, placés en revue.

Couverture par compétition et saison (candidats / évalués / exclus) :

| Compétition · saison | Candidats | Évalués | Exclus |
|---|---|---|---|
| Premier League · 2025/26 | 290 | 276 | 14 |
| Premier League · 2026/27 | 28 | 22 | 6 |
| Ligue 1 · 2025/26 | 215 | 213 | 2 |
| Ligue 1 · 2026/27 | 19 | 16 | 3 |
| Bundesliga · 2025/26 | 233 | 219 | 14 |
| Serie A · 2025/26 | 290 | 276 | 14 |
| La Liga · 2025/26 | 279 | 256 | 23 |

## 5. Traçabilité live (priorité 5)

Tests automatisés (`backend/tests/test_matchiq_v2_live_journal.py`), base
temporaire isolée, match de test à coup d'envoi futur :

1. création d'une prédiction pré-match → **6 marchés** enregistrés ;
2. toutes les probabilités servies sont stockées à l'identique ;
3. version de modèle, mode et couverture enregistrés ;
4. cutoff de données (`inputs_cutoff`) enregistré ;
5. probabilités d'origine conservées après règlement ;
6. résultat importé (`matches.home_score/away_score`) puis
   `POST /api/v2/journal/settle` → 6 issues réglées ;
7. métriques calculées (exactitude, Brier, log loss, par marché, calibration) ;
8. historique consultable via `GET /api/v2/journal` ;
9. rejouer l'analyse ne crée aucun doublon (idempotence) ;
10. après le coup d'envoi, la route renvoie **409** et `record_predictions`
    refuse d'écrire une prédiction live (retour 0).

En conditions réelles : **12 lignes `is_backtest = 0`** sur 2 matchs (6 marchés
chacun) — Everton–Liverpool en `individual_collective` et
Udinese–Fiorentina en `collective_only` —, version `matchiq-2.0.0`, libellés
serveur (« Victoire domicile », « Les deux équipes marquent : oui »).
Les 8 046 lignes de backtest restent séparées (`is_backtest = 1`).

## 6. Tests (priorité 6)

`pytest backend/tests -q` → **481 passed, 0 failed**, 13,6 s.

Les deux échecs préexistants de `test_matchiq_virtual_betting.py` sont corrigés
**sans toucher à la logique métier** : leurs fixtures utilisaient la date fixe
`2026-11-10`, devenue passée. Elles calculent désormais un coup d'envoi à
`maintenant + 30 jours`, ce qui garde le scénario « capture avant coup d'envoi »
valable quelle que soit la date d'exécution.

Nouveaux tests : `test_matchiq_v2_live_journal.py` (3), 
`test_matchiq_v2_refresh.py` (5), et les tests existants de la couche 2.0
adaptés aux modes explicites (29).

## 7. Actualisation des données (priorité 7)

`backend/app/v2/refresh.py` + `scripts/matchiq_v2_refresh.py`
(+ `GET /api/v2/refresh/status`, `POST /api/v2/refresh/run`).

| Tâche | Ce qu'elle fait | Fréquence minimale |
|---|---|---|
| `results` | consolide dans `historical_matches` les matchs terminés de `matches` absents | 6 h |
| `player_stats` | met à jour les statistiques par match (FPL, cache TTL) | 12 h |
| `player_profiles` | recalcule et persiste `player_ratings` | 12 h |

- Aucun appel réseau à l'ouverture de l'interface : `GET /refresh/status` est
  en lecture seule ; l'exécution est un `POST` explicite ou le CLI.
- Verrou `refresh:lock` (45 min) : un second lancement simultané est refusé.
- Erreurs isolées par tâche, consignées dans `player_sync_state` et
  `matchiq_source_sync_status`, sans altérer les données existantes.
- Exécution réelle : `results` a ajouté **204 résultats** (30 352 → 30 556,
  aucune ligne supprimée), `player_profiles` a persisté **461 profils**.

## 8. Validation API et visuelle (priorité 8)

Routes vérifiées en HTTP réel (`uvicorn` sur 127.0.0.1) et par `TestClient` :

| Route | Résultat |
|---|---|
| `GET /api/v2/coverage` | 200 — 782 joueurs avec minutes, 461 notés, 20 équipes |
| `GET /api/v2/teams` | 200 — 20 équipes avec effectif |
| `GET /api/v2/teams/{id}/squad` | 200 — 25 joueurs, XI, Δ, changements |
| `GET /api/v2/players/{key}/profile` | 200 — fenêtres 3/5/10, par 90, fiabilité |
| `GET /api/v2/matches/upcoming` | 200 — matchs réels à venir |
| `GET /api/predictions/pre-match/{id}` | 200 — mode, XI, probabilités, libellés |
| `GET /api/v2/journal` | 200 — 12 prédictions live (2 matchs) |
| `POST /api/v2/journal/settle` | 200 — idempotent |
| `GET /api/v2/validation` | 200 — dernier backtest (1 341 évalués) |
| `GET /api/v2/refresh/status` | 200 — fraîcheur par tâche |

Interface : nouvelle page **« Intelligence unifiée »** (nav dédiée,
`frontend/matchiq-unified.js`). Vérifiée dans un navigateur réel
(`docs/matchiq-v2/screenshots/unified-page.png`) :

- **Analyse d'un match** : Everton–Liverpool → mode `Individuel + collectif`,
  Δ domicile −0,0150, Δ extérieur −0,0055, fusion active, motif
  `xi_differs_from_reference`, buts attendus 1,10–1,57 ; Udinese–Fiorentina →
  mode `Collectif uniquement`, Δ 0,0000, fusion inactive, motif
  `individual_data_insufficient`.
- **Probabilités** : table complète avec les **libellés serveur**
  (« Victoire domicile », « Pas de match nul (12) », « Les deux équipes
  marquent : oui », « Plus de 2,5 buts ») et la cote équitable recalculée.
- **Fiche équipe** : 25 joueurs Everton, XI modifié (Δ −0,0448), changements
  nommés (Merlin Röhl sortant 0,248 ; Ainsley Maitland-Niles entrant 0,131).
- **Fiche joueur** : clic sur une ligne → profil réel (minutes 990, 11 matchs,
  100 % de titularisations, xG/xA par 90, tacles, note de poste, fiabilité
  0,42, fenêtres 3/5/10).
- **Journal live** : 12 prédictions (2 matchs), mode et version affichés ; **fraîcheur** :
  `results` à jour, `player_stats` et `player_profiles` horodatés.

Aucune erreur console pendant les interactions.

## 9. Conditions de fin — vérification

| Exigence | Preuve |
|---|---|
| volume réel de stats individuelles | 8 020 lignes / 782 joueurs (dont 7 910 FPL) |
| % de matchs avec assez de joueurs | 100 % des 31 rencontres où les deux clubs ont un effectif ; 1,5 % du backtest toutes compétitions |
| matchs en mode fusionné | 20 sur 1 341 |
| matchs en collectif seul | 1 321 |
| effet réel des variables individuelles | 9 matchs, Δ moyen 0,0267, shift max 2,35 pt |
| comparaison sur échantillon commun | 3 modèles, 1 341 matchs identiques |
| tests | 481 réussis, 0 échec |
| prédiction live créable et réglable | 3 tests dédiés + 6 lignes réelles |
| état de l'actualisation | 3 tâches, verrou, fraîcheur, +204 résultats |

## 10. Ce que cette phase ne prouve pas

- **La fusion n'améliore pas les prédictions** : elle est active, mesurée, mais
  neutre à légèrement négative sur 20 matchs. Aucune supériorité n'est revendiquée.
- **La couverture individuelle est mono-compétition** : seule la Premier League
  dispose de statistiques par match exploitables ; les quatre autres
  championnats restent en `collective_only`.
- **Aucune donnée de blessure ni de composition officielle** : les chemins de
  code existent, les données non. Aucun XI confirmé n'a été utilisé.
- **Aucun ROI** : la base ne contient pas de cotes historiques.
- **Le journal live reste mince** : 2 matchs, 12 lignes, 0 réglée à ce jour
  (les matchs ont lieu le 29/11/2026).
- **L'actualisation ne couvre pas le calendrier distant** : seules la
  consolidation locale et la source FPL sont automatisées ; les fournisseurs de
  calendrier restent pilotés par leurs routes existantes.

## 11. Reproductibilité

```
# données individuelles (≈ 674 requêtes, cache disque)
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_player_import --max-players 0

# rapport de couverture
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_player_coverage

# backtest (5 championnats, 365 jours)
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_backtest --days 365 --limit 1600 \
  --families "england premier league,spain la liga,italy serie a,germany bundesliga,france ligue 1"

# actualisation
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --job all

# tests
.venv/bin/python -m pytest backend/tests -q
```

## 12. Fichiers ajoutés ou modifiés

**Ajoutés** : `backend/app/v2/refresh.py`, `scripts/matchiq_v2_player_import.py`,
`scripts/matchiq_v2_player_coverage.py`, `scripts/matchiq_v2_refresh.py`,
`frontend/matchiq-unified.js`,
`backend/tests/test_matchiq_v2_live_journal.py`,
`backend/tests/test_matchiq_v2_refresh.py`.

**Modifiés** : `backend/app/v2/player_intelligence.py` (v2.1),
`backend/app/v2/unified_context.py` (v2.1, modes et XI),
`backend/app/v2/player_registry.py` (postes complets),
`backend/app/v2/team_registry.py` (alias inter-compétitions refusés),
`backend/app/v2/journal.py` (garde coup d'envoi),
`backend/app/prediction_engine.py` (mode `insufficient_data`),
`backend/app/main.py` (routes v2 joueurs/équipes/matchs/actualisation),
`scripts/matchiq_v2_backtest.py` (3 modèles, modes, périodes, contrôles),
`frontend/index.html` (page Intelligence unifiée),
`backend/tests/test_matchiq_v2_foundations.py` (modes explicites, dates),
`backend/tests/test_matchiq_virtual_betting.py` (dates dynamiques).
