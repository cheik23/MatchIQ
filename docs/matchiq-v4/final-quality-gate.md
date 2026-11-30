# MatchIQ 4.0 — dernier gate scientifique et technique

**Date du gate :** 2026-11-29T17:50:45+00:00

**Périmètre :** disponibilité temporelle, distributions de scores, réconciliation 12/11, alias, backtest strict, valeur, CLV, navigateur, concurrence.

**Verdict : PARTIELLEMENT VALIDÉ.** La disponibilité temporelle, la grille adaptative, la réconciliation et la concurrence sont mesurées. La performance prédictive n'est pas démontrée et la CLV reste non mesurable. **MatchIQ 4.0 n'est pas déclaré entièrement validé.**

Aucun commit, push, déploiement, achat, appel API payant ni pari réel n'a été effectué. Aucun score, horodatage ou composition n'a été inventé. Aucune donnée n'a été supprimée.

Les chiffres de ce document sont ceux des rapports JSON de `reports/matchiq_v4/`. En cas d'écart, le JSON fait foi.

Les rapports antérieurs sont conservés pour l'historique. `reconciliation_final.json` remplace `reconciliation.json` et `data_quality.json` pour les chiffres de ce gate ; ces deux derniers ne doivent plus être cités comme état courant.

---

## 1. Disponibilité temporelle — VALIDÉ

### Règle appliquée

Pour chaque information :

- `available_at = max(publication_at, captured_at)` ;
- `publication_at` = `observed_at` s'il existe, sinon `updateAt` / `updatedAt` / `updated_at` / `lastUpdated` du `raw_json` ; jamais inventé ;
- `valid_from = kickoff + 120 minutes` (fin physique minimale) ;
- `decision_at` = instant UTC de la prédiction cible.

Une information n'est utilisée que si **`available_at <= decision_at` ET `valid_from <= decision_at`**, en UTC. La date de la rencontre n'est jamais une preuve de disponibilité.

Le filtre exact est en Python (`backend/app/v3/temporal.py`) ; la clause SQL `date()` ne sert que de garde grossier et ne décide pas seule.

### Population

| Élément | Valeur |
|---|---:|
| Lignes `player_match_stats` | 8 020 |
| Source FPL | 7 910 |
| Source KickoffAPI | 110 |
| Preuve `observed_at` | 7 910 |
| Preuve `updateAt` fournisseur | 110 |
| Disponibilité inconnue | 0 |
| `available_at` après le coup d'envoi | 7 616 |
| `observed_at` avant `fixture_date` | 404 |

### Les 7 910 lignes FPL

La colonne `observed_at` n'est pas NULL, mais elle contient l'**horodatage d'import en bloc** : 2026-11-28T22:27:00.590356Z à 2026-11-28T22:29:38.021962Z. L'écart maximal avec `captured_at` est de 0,049 s. Aucun champ d'observation fournisseur n'existe dans le `raw_json`.

Conclusion : la disponibilité historique de ces lignes **avant l'import du 28/11 22:27 UTC n'est pas prouvable**. Leur `observed_at` n'est pas une preuve d'observation de la source. Elles restent en base et sont utilisables pour des analyses descriptives clairement datées, pas pour reconstruire une prédiction pré-match antérieure à l'import.

### Les 404 lignes antérieures à `fixture_date`

- 404 lignes, toutes FPL ;
- dates de rencontre : 2026-11-29T12:00Z à 2026-11-29T16:30Z ;
- 404 lignes à 0 minute ;
- aucune performance de match (buts, passes, tacles, arrêts absents ou nuls) ;
- ce sont des **lignes de calendrier pré-match** importées avant la rencontre, avec des agrégats de saison/bootstrap dans certains champs.

Un `observed_at` antérieur au coup d'envoi est normal pour une information pré-match. Ces lignes ne sont ni incorrectes ni des fuites : `valid_from = kickoff + 120 min` les rend inutilisables pour une décision prise avant la rencontre. Elles ne servent pas de statistiques post-match.

### Couverture historique

| Élément | Valeur |
|---|---:|
| Rencontres historiques | 31 885 |
| Rencontres après l'import FPL | 4 |
| Rencontres antérieures avec 0 ligne joueur disponible à la décision | 31 881 |

Le backtest strict est donc **collectif seul**. Il n'existe pas de couverture individuelle historique permettant de démontrer une performance individuelle.

### Contrôles de fuite du backtest strict

| Contrôle | Valeur |
|---|---:|
| `history_after_kickoff` | 0 |
| `as_of_mismatch` | 0 |
| `profile_bucket_after_kickoff` | 0 |

### Clés de cache

Les distributions de poste, les priors et les distributions adverses sont indexés par `as_of` complet, pas par jour. Deux instants du même jour créent deux entrées ; une distribution calculée pour un instant postérieur ne peut pas être réutilisée pour un instant antérieur.

### Tests temporels

12 tests temporels PASS dans `backend/tests/test_matchiq_v4_temporal_strict.py` (19 nœuds au total avec les tests de grille) :

- information observée après la prédiction exclue ;
- information observée avant la prédiction utilisable si valide ;
- rencontre antérieure du même jour utilisable seulement une fois terminée ;
- donnée future toujours exclue ;
- disponibilité inconnue exclue du calcul strict ;
- `updateAt` fournisseur utilisé comme publication, pas comme coup d'envoi deviné ;
- collecte avant coup d'envoi ne rend pas une statistique disponible ;
- raisons de validité explicites ;
- agrégats de saison sans rencontre future ;
- résultats d'équipe exigeant une rencontre terminée ;
- clé de cache complète ;
- filtre d'historique rejetant les lignes en cours ;
- sommes 1X2 et grille testées aux lambdas annoncés.

---

## 2. Distributions de scores — CORRIGÉ

### Correction

La grille fixe 9×9 était renormalisée alors que la masse hors grille atteignait **4,972067 %** dans le scénario 0,266574 / 4,69. La distribution était donc conditionnelle à la grille, présentée à tort comme complète.

La grille est désormais adaptative : elle augmente avec les lambdas et avec la masse de queue, avec un plafond de 80 et une tolérance de masse omise de **1e-9**. Si le plafond est atteint avec une queue supérieure à la tolérance, le statut est `truncated_at_cap` et les probabilités sont explicitement conditionnelles.

### Scénario demandé

| Élément | Valeur |
|---|---:|
| `lambda_home` | 0,266574 |
| `lambda_away` | 4,69 |
| `max_goals` demandé | 8 |
| Grille effective | 24×24 (scores 0 à 23 inclus) |
| Cellules | 576 |
| Masse couverte avant normalisation | 0,999999999767 |
| Masse omise | 2,33e-10 |
| Facteur de normalisation | 1,000000000233 |
| Statut | `complete` |

### Probabilités

| Marché | Valeur |
|---|---:|
| Victoire domicile | 0,0037240151508389978 |
| Match nul | 0,01899810835694526 |
| Victoire extérieur | 0,9772778764922164 |
| Somme 1X2 | 1,0000000000000007 |
| Erreur de somme | 7e-16 |
| Over 2,5 | 0,8716424825229725 |
| Under 2,5 | 0,12835751747702748 |
| BTTS oui | 0,23185099149134353 |
| BTTS non | 0,7681490085086576 |

Scores les plus probables : 0-4 (0,1418624290791265), 0-5 (0,1330669584762205), 0-3 (0,12099141072846593).

### Prix

| Élément | Valeur |
|---|---:|
| Cote équitable domicile | 268,5273715319623 |
| Cote équitable nul | 52,636819477578335 |
| Cote équitable extérieur | 1,0232504224789587 |
| Cote de marché | non disponible |
| Probabilité implicite | non calculable |
| Edge | non calculable |
| EV par unité | non calculable |

Le laboratoire affiche séparément lambda, probabilité, cote équitable, cote de marché et EV. Sans cote de marché, l'EV reste `null`. Le scénario est mathématiquement vérifiable. Les entrées 0,266574 et 4,69 sont des **buts attendus (lambda)** : 4,69 est bien l'espérance de buts extérieure demandée, pas une cote. Ce scénario de stress ne prouve pas la validité footballistique des entrées.

### Ancienne grille 9×9

| Élément | Valeur |
|---|---:|
| Masse omise | 0,04972066900176153 |
| 1X2 brut | 0,372402 / 1,899811 / 92,755721 % |
| 1X2 renormalisé | 0,391886 / 1,999213 / 97,608901 % |

La division par 0,950279 gonfle les probabilités d'environ 5,2 % et transforme une probabilité conditionnelle en apparence de distribution complète. C'est le biais supprimé.

### Tests

Les sommes 1X2 sont contrôlées à 1e-12 pour (1,45 ; 1,05), (0,266574 ; 4,69), (3 ; 3), (6 ; 6) et (0,02 ; 0,02). La grille croît avec les lambdas, la queue est contrôlée, et une grille plafonnée est déclarée conditionnelle, jamais complète.

Le laboratoire reste un **simulateur exploratoire**, ni entraîné ni calibré sur des résultats réels.

---

## 3. Écart 12 / 11 scores futurs — VALIDÉ

### Enregistrement concerné

| Champ | Valeur |
|---|---|
| Identifiant | `football-data-org:555101` |
| Compétition | Brazil · Campeonato Brasileiro Série A |
| Domicile | Botafogo FR |
| Extérieur | EC Bahia |
| Score | 1-2 |
| Coup d'envoi | 2026-11-29T00:00:00+00:00 |
| Mise à jour | 2026-11-29T05:40:01.585267+00:00 |
| Source | football-data.org |
| État | rencontre terminée bien avant 13:42 UTC (fin physique au plus tard 02:00 UTC) |

### Cause

L'ancien rapport comparait la chaîne ISO `2026-11-29T00:00:00+00:00` à `datetime('now')` rendu par SQLite avec un espace (`2026-11-29 13:42:00`). Le caractère `T` (84) est supérieur à l'espace (32) : toute heure du même jour était classée future. Le script `scripts/matchiq_v4_final_summary.py` compare désormais des instants UTC parsés en Python.

### Conséquence

- 11 scores futurs, pas 12 ;
- 11 lignes de quarantaine ;
- la 12e ligne est 555101, déjà passée ;
- aucun score modifié ;
- aucune ligne supprimée ;
- aucun conflit de score pour 555101.

### Conflits ouverts

| Type | Lignes |
|---|---:|
| Horaires | 22 |
| Scores futurs en quarantaine | 11 |
| `home_score` | 5 |
| `away_score` | 7 |
| **Total** | **45** |

Les **12 lignes de score historiques contradictoires** sont distinctes des 11 scores futurs. Les 45 lignes ouvertes portent sur 40 rencontres. Aucune fusion par ressemblance de nom ; aucun score futur n'est utilisé pour le règlement.

---

## 4. Alias ambigus — PARTIELLEMENT VALIDÉ (une ambiguïté ouverte)

| Élément | Valeur |
|---|---:|
| Lignes d'alias | 12 163 |
| Clés distinctes | 5 602 |
| Clés ambiguës | 812 |
| Lignes ambiguës | 2 584 |

### Ventilation

| Catégorie | Valeur |
|---|---:|
| Même club sous plusieurs compétitions | 811 clés |
| Libellé réellement partagé entre clubs | 1 clé |
| Alias `newcastle` | 3 lignes, 2 `team_id` |
| Crosswalk entre identifiants fournisseurs | 0 |
| Lignes avec `team_id` propre à leur source | 12 163 |
| Backfill historique | 12 161 lignes, confiance 0,9 |
| Bootstrap FPL | 2 lignes, confiance 1,0 |

Les 811 clés multi-compétitions partagent le même slug de club sous des préfixes de compétition différents. Le seul vrai partage est `newcastle` : `angleterre-league-cup:newcastle` et `england-premier-league:newcastle-united`, sur 3 lignes et 3 compétitions (dont une portée vide).

**Aucun identifiant fournisseur commun ne relie deux sources.** Les liens reposent sur le slug interne, pas sur un crosswalk fournisseur. Aucune fusion n'est faite sur le seul nom ; `newcastle` reste deux identités distinctes.

### File de résolution

| Élément | Valeur |
|---|---:|
| Entrées | 29 |
| Ouvertes | 15 |
| Résolues | 14 |
| Motif ouvert | `membership_team_unresolved` |

Les 15 ouvertes incluent notamment Arsenal, Aston Villa, Bournemouth, Brentford, Chelsea, Crystal Palace, Everton, Fulham, Liverpool, Man City, Man Utd, Sunderland, 1. FC Köln, 1. FC Magdeburg et AD Ceuta FC. Ces appartenances ne servent pas à une identité de club.

23 rencontres du backtest strict sont en abstention `identity_unresolved` ; elles sont exclues, pas imputées.

---

## 5. Backtest après correction temporelle — mesure VALIDÉE, performance NON VALIDÉE

### Populations

| Élément | Valeur |
|---|---:|
| Lignes chargées | 31 885 |
| Lignes après déduplication | 31 730 |
| Candidats | 2 904 |
| Évalués | 2 354 |
| Exclus | 550 |
| Taux d'abstention | 18,9394 % |
| `abstain:insufficient_history` | 507 |
| `abstain:identity_unresolved` | 23 |
| `insufficient_history` | 20 |
| Mode collectif seul | 2 354 |
| Mode individuel + collectif | 0 |
| Rencontres ajustées par fusion | 0 |
| Prédictions évaluées | 11 770 |
| dont 1X2 | 7 062 |
| dont over 2,5 | 2 354 |
| dont BTTS | 2 354 |

Les 550 exclusions sont exposées, pas retirées pour embellir le résultat. Les 507 et 20 sont des historiques insuffisants ; les 23 sont des identités non résolues.

### Comparaison sur exactement les mêmes 2 354 rencontres

| Variante | Accuracy | Brier | Log-loss | ECE |
|---|---:|---:|---:|---:|
| Legacy | 0,499150 | 0,612919 | 1,023283 | 0,012860 |
| Collectif | 0,516992 | 0,595299 | 0,997437 | 0,014006 |
| Fusion | 0,516992 | 0,595299 | 0,997437 | 0,014006 |
| Classe majoritaire | 0,438400 | 0,649200 | 1,073300 | non calculé |

La fusion est identique au collectif : aucune rencontre n'a reçu d'ajustement individuel.

### Intervalles de confiance à 95 % (2 000 rééchantillonnages)

| Variante | Accuracy | Brier | Log-loss |
|---|---|---|---|
| Legacy | 0,479184 – 0,518267 | 0,601176 – 0,625199 | 1,006523 – 1,040685 |
| Collectif | 0,497441 – 0,536534 | 0,582664 – 0,607825 | 0,979734 – 1,015809 |

Le gain collectif vs legacy est de +1,78 point d'accuracy, mais **les intervalles se chevauchent**. Ce n'est pas une supériorité statistiquement démontrée.

### Distribution des argmax

| Variante | Domicile | Nul | Extérieur |
|---|---:|---:|---:|
| Legacy | 1 622 | 7 | 725 |
| Collectif | 1 593 | 1 | 760 |

Le modèle collectif ne prédit le nul qu'**une fois sur 2 354 rencontres**. L'accuracy globale supérieure à 50 % ne compense pas cette faiblesse structurelle du 1X2.

### Marchés binaires

| Marché | Accuracy | Brier | Log-loss | ECE | Fréquence de base | Écart |
|---|---:|---:|---:|---:|---:|---:|
| Over 2,5 | 0,570518 | 0,245134 | 0,682968 | 0,039132 | 0,547154 | +2,34 pts |
| BTTS oui | 0,578165 | 0,244637 | 0,682591 | 0,031864 | 0,556075 | +2,21 pts |

IC 95 % over 2,5 : accuracy 0,549278 – 0,589635 ; Brier 0,240515 – 0,249977 ; log-loss 0,673273 – 0,693150.
IC 95 % BTTS : accuracy 0,557349 – 0,597706 ; Brier 0,240861 – 0,248588 ; log-loss 0,674858 – 0,690864.

Les écarts sont positifs mais modestes, avec des IC larges. Ce n'est pas un avantage exploitable prouvé.

### Référence stockée antérieure

| Élément | Valeur |
|---|---:|
| Rencontres | 2 486 |
| Prédictions | 12 430 |
| Accuracy | 0,519710 |
| Brier | 0,594022 |
| Log-loss | 0,995818 |
| ECE | 0,014225 |
| `inputs_cutoff == kickoff` | 2 483 (99,8793 %) |
| Over 2,5 | 0,568383 / 0,244887 / 0,682482 / ECE 0,031120 |
| BTTS | 0,569590 / 0,245409 / 0,684170 / ECE 0,033403 |

Cette population n'applique aucune règle `available_at` / `valid_from` : `inputs_cutoff` est fixé au coup d'envoi. Elle n'est **pas comparable match à match** aux 2 354 rencontres strictes.

Un ancien recalcul donnait 2 417 rencontres, Brier 0,592994, log-loss 0,994247 et accuracy 0,520480 à partir des 14 502 lignes d'issues regroupées par `fixture_key`. Cette population de 2 417 est encore différente des 2 486 rencontres stockées avec score et des 2 354 du strict.

### Lecture

- La mesure est reproductible et les exclusions sont comptées.
- Aucune performance prédictive exploitable n'est démontrée : IC chevauchants, aucun ROI, aucune cote, aucun CLV.
- Le backtest est **collectif seul** ; la performance individuelle n'est pas démontrable.
- La fenêtre d'un an interdit toute extrapolation à d'autres saisons.
- 23 identités non résolues et 527 historiques insuffisants sont exclus, sans imputation.
- Les 2 354 rencontres strictes et les 2 486 stockées ne se recouvrent pas exactement.

---

## 6. Verrouillage de la valeur — CORRIGÉ

| Élément | Valeur |
|---|---|
| Marchés validés | `away_win`, `home_win` |
| Modèles de calibration | `identity` pour les deux |
| Méthode affichée par la route | `platt` (défaut de réponse, aucun modèle calibré appliqué) |
| `value_eligible_markets` | `[]` |
| Recommandations valeur publiées | 0 |
| Cotes disponibles mais aucun appel valeur | 5 |
| Prédictions sans cote fraîche | 10 |
| Historique insuffisant | 168 |

La calibration et l'éligibilité valeur sont deux champs indépendants : `identity` peut être « validé » pour la calibration tout en restant inéligible à une recommandation valeur. Aucun modèle `identity` ne peut produire une recommandation valeur confirmée.

Aucun contournement V3 n'a été trouvé : la route de calibration renvoie `value_eligible_markets=[]`, le service de recommandation bloque les marchés non éligibles et les tests couvrent ce verrou.

Aucun endpoint V4 ne publie de value bet. `/api/v4/risk/stake` est un **calculateur manuel** : probabilité et cote sont fournies par l'appelant, aucune sélection n'est publiée, aucune cote de marché n'est injectée. Ce n'est pas un contournement.

Aucune cote historique ou périmée n'est présentée comme actuelle : 5 cotes fraîches sont bloquées faute de marché éligible, 10 prédictions restent sans cote fraîche, 0 recommandation est publiée. Le nombre de recommandations n'a pas été augmenté artificiellement.

---

## 7. CLV et cotes — BLOQUÉ PAR LES DONNÉES

| Élément | Valeur |
|---|---:|
| Snapshots | 2 332 |
| Rencontres avec cotes | 20 |
| Bookmakers | 9 |
| Fenêtre de capture | 2026-11-29T05:46:06Z – 2026-11-29T17:15:28Z |
| Séries | 1 890 |
| Séries avec au moins 2 points | 442 |
| Clôtures confirmées | 95 |
| Rencontres avec clôture confirmée | 1 |
| Séries complètes début → clôture | 66 |
| Points de clôture isolés | 29 |
| Prix réellement pris | 0 |
| Observations CLV | 0 |

### Clarification des 95 séries

Les 95 séries de clôture recensées précédemment étaient des séries dont le dernier point tombe dans les 90 minutes avant le coup d'envoi, sur la **seule rencontre déjà commencée** (`espn-ita.1-401875031`). Elles se décomposent en :

- **66 séries complètes** avec au moins deux points, dont un début et une clôture ;
- **29 points de clôture isolés**, sans point antérieur.

Une rencontre encore à venir peut avoir un prix récent dans les 90 minutes avant le coup d'envoi : c'est un **prix courant**, pas une clôture, et il n'est pas compté dans les 95.

### Pourquoi la CLV reste indisponible

Aucune cote n'a été réellement prise au moment d'une décision. Il existe des prix de clôture pour une rencontre, mais aucun prix pris au moment de la décision à comparer. **CLV = non mesurable ; aucun CLV simulé.** Le ROI et l'efficacité de marché restent non mesurables.

---

## 8. Validation navigateur et API — PARTIELLEMENT VALIDÉ

11 parcours chargés après les correctifs :

| Section | Statut | Constat |
|---|---|---|
| Analyse avancée | VALIDÉ | Libellés de marchés fournis par le serveur. |
| Contexte et limites | VALIDÉ | Collectif seul, fusion inactive, `odds_missing` et limites non calibrées affichés ; 1 553 résultats historiques retenus avant le coup d'envoi. |
| Betting Intelligence | VALIDÉ | 8 évaluations, 0 valeur, 1 à surveiller, 3 sans sélection. |
| Cotes et Value | VALIDÉ | 0 value ; API 17:46 : 668 rencontres scannées, 500 prédictions calculées, 168 historiques insuffisants, 5 cotes fraîches bloquées, 10 sans cote fraîche. Le KPI « Matchs analysés » affiche 500 (prédictions calculées), pas 668 (rencontres scannées). |
| Laboratoire | VALIDÉ | 0,4 / 1,9 / 97,7 %, somme 100,00 %, grille 24×24 (0–23), queue 2,33e-10, cote équitable affichée, EV non calculable. |
| Intelligence unifiée | VALIDÉ | 782 joueurs avec minutes, 674 avec xG, 22 équipes, 34 contextes collectifs, 2 contextes individuels ; libellés serveur. |
| Classement joueurs | VALIDÉ | 25 joueurs, colonne équipe lisible (`manchester city`). |
| Sources et santé | VALIDÉ | KickoffAPI 80/80 épuisé, statistiques joueurs `stale`. |
| Journal | VALIDÉ | 36 prédictions live, 0 réglée, exactitude non calculable. |
| Paris simulés | VALIDÉ | 1 000 € de bankroll, 0 ticket, ROI N/D. |
| Analyste IA | PARTIELLEMENT VALIDÉ | Formulaire, modèle Ollama `qwen3:14b`, sélecteur de match et avertissement affichés ; aucun rapport généré ni relu pendant cette passe. |

**Panne réseau du classement joueurs rejouée :** fetch patché sur `/api/v4/players/rankings`, message « Classement indisponible : Failed to fetch » et statut « Indisponible », tableau vidé sans donnée périmée ; fetch restauré, rechargement à 25 joueurs réussi.

**Console :** 1 erreur 404 `/api/rankings/sportapi/standings?competition_id=9` observée pendant la navigation Classements, suivie du fallback 200 `/api/rankings/official-standings`. Aucune autre erreur bloquante.

Les cas d'informations manquantes, de cotes périmées, de données temporelles exclues et de décisions non éligibles sont couverts par les états affichés (0 value, 5 cotes fraîches bloquées, 168 historiques insuffisants, 23 identités non résolues). Les 11 sections ont été rouvertes après les correctifs ; la section Analyste IA n'a pas été générée.

---

## 9. Concurrence et performance — PARTIELLEMENT VALIDÉ

Test borné : **6 workers × 12 requêtes**, 8 routes de lecture et de décision. Aucune charge excessive.

| Route | Froid (s) | p50 (s) | p95 (s) | Statuts |
|---|---:|---:|---:|---|
| `/api/health` | 0,0091 | 0,0514 | 0,0570 | 12×200 |
| `/api/v4/health` | 0,0204 | 0,0467 | 0,0643 | 12×200 |
| Prédiction pré-match | 1,4039 | 48,0782 | 92,0383 | 12×200 |
| Classement joueurs | 0,0051 | 0,0370 | 0,0631 | 12×200 |
| Décisions à venir | 7,1729 | 0,0607 | 0,0760 | 12×200 |
| Classement officiel | 0,0039 | 0,0141 | 0,0212 | 12×200 |
| Sources | 0,0131 | 0,0476 | 0,0822 | 12×200 |
| Journal | 0,0103 | 0,1352 | 0,2243 | 12×200 |

- **0 erreur**, tous les statuts sont 200 ;
- **aucun deadlock** ;
- 12 corps identiques pour la prédiction pré-match ;
- décisions et `/api/v4/health` : 6/6 corps identiques après retrait de `generated_at` / `cache` ;
- `PRAGMA integrity_check` = `ok` après la charge ;
- `PRAGMA foreign_key_check` = 0 ;
- `journal_mode = wal` ;
- santé 200 après la charge.

**Réserve :** la prédiction pré-match est CPU-bound et se sérialise. p95 de 92 s pour 12 requêtes simultanées, mur total 115,2494 s, malgré un corps identique. C'est une limite de capacité, pas une corruption ni un cache incohérent.

---

## 10. Tests et vérifications

| Vérification | Résultat |
|---|---|
| Tests ciblés | 81 passed |
| Suite complète | 591 passed, 1 warning |
| `compileall` | exit 0 |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | 0 |
| `git diff --check` | Voir ci-dessous |

**`git diff --check` :** aucune source applicative suivie n'a été modifiée par cette passe (seuls des scripts `.tmp` et les livrables non suivis ont été écrits). La base suivie a reçu des écritures de journal et de snapshots de cotes pendant les appels de validation, sans suppression.

Le contrôle `git diff --check` reste en échec **préexistant** sur `backend/tests/test_recommendation_service.py:157: new blank line at EOF`. Le contrôle de l'arbre complet ajoute `backend/app/openfootball_provider.py:528: new blank line at EOF`.

Ces lignes vides ne relèvent pas de cette passe et n'ont pas été corrigées pour ne pas élargir le périmètre. Aucun autre problème de whitespace n'a été introduit.

---

## 11. Points encore bloqués

| Blocage | Statut |
|---|---|
| Quota API-Football / KickoffAPI épuisé (80/80) | BLOQUÉ PAR LE FOURNISSEUR |
| 0 cote réellement prise : CLV, ROI, efficacité non mesurables | BLOQUÉ PAR LES DONNÉES |
| 11 scores futurs en quarantaine, 12 lignes de score historiques non tranchées | BLOQUÉ PAR LES DONNÉES |
| 22 conflits d'horaire ouverts | BLOQUÉ PAR LES DONNÉES |
| 7 910 lignes FPL sans observation fournisseur avant l'import | BLOQUÉ PAR LES DONNÉES |
| 31 881 rencontres sans statistique joueur disponible | BLOQUÉ PAR LES DONNÉES |
| 1 alias réellement partagé (`newcastle`), 15 appartenances ouvertes | PARTIELLEMENT VALIDÉ |
| Révision des sources non figée | NON MESURABLE |
| Prédiction pré-match CPU-bound (p95 92 s sous 6 workers) | PARTIELLEMENT VALIDÉ |
| Laboratoire exploratoire, non entraîné ni calibré | NON VALIDÉ comme modèle |
| Performance prédictive et rentabilité | NON DÉMONTRÉES |

### Conditions de sortie

- La règle temporelle est démontrée par des tests d'horodatage, pas seulement par un filtre de date.
- La grille adaptative contrôle la masse hors grille et la somme 1X2.
- L'écart 12/11 est expliqué par un bug de comparaison, sans modification de score.
- Les 812 alias sont ventilés sans fusion par le nom.
- Le backtest strict expose ses exclusions et compare les modèles sur les mêmes rencontres.
- Le verrou valeur reste actif : 0 recommandation.
- La CLV reste indisponible : 0 prix pris.
- 10 sections navigateur sont validées ; l'Analyste IA n'est validé que pour son formulaire et son statut, pas pour un rapport généré.
- La concurrence est mesurée, avec une réserve de latence assumée.

**Conclusion : MatchIQ 4.0 reste PARTIELLEMENT VALIDÉ. Les corrections demandées sont appliquées et vérifiées, mais la 4.0 ne peut pas être déclarée entièrement validée tant que la disponibilité historique des statistiques joueurs, une performance prédictive mesurée et une CLV réelle ne sont pas démontrées.**
