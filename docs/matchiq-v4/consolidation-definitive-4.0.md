# MatchIQ 4.0 — consolidation définitive

**Date de clôture :** 30 novembre 2026 (mesures du 29/11 à 23:00–23:35 UTC)
**Périmètre :** achèvement du développement local, audit, corrections, vérifications.
**Principe :** chaque chiffre de ce document provient d'un rapport de `reports/matchiq_v4/` ou d'une requête SQLite exécutée pendant la campagne. Aucune valeur n'est estimée, complétée ou inventée.

> Aucune donnée historique n'a été supprimée, aucune prédiction réécrite, aucune identité ambiguë fusionnée, aucun appel payant supplémentaire effectué, aucun message envoyé à un fournisseur externe, aucun déploiement, aucun commit.

---

## 1. État de référence du dépôt

| Élément | Valeur mesurée |
|---|---|
| Branche | `main` |
| HEAD | `6f4b1f0` — *Prepare MatchIQ for public deployment* |
| Entrées modifiées / ajoutées | 239 |
| Base de travail | `backend/matchiq.sqlite3` |
| Mode journal SQLite | WAL |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | 0 violation |
| Pages SQLite | 133 044 × 4 096 octets |
| Serveur local | `uvicorn 127.0.0.1:8013`, `/health` 200 |

Les fichiers `matchiq.sqlite3` à la racine du dépôt sont vides et ne sont pas utilisés. Les archives `.matchiq-backups/*.sqlite3` sont illisibles ; la seule sauvegarde exploitable de la campagne est la copie applicative réalisée avant les modifications de schéma, complétée par le journal WAL.

---

## 2. Interface et intelligence unifiée

### 2.1 Source de vérité unique

`backend/app/v2/unified_context.py::coverage_report()` est la seule source des KPI persistés. Il renvoie :

- la **population** (`match_analysis_context`, une ligne par rencontre et par dernière version écrite) ;
- le **total** `contexts` ;
- les trois modes : `contexts_individual`, `contexts_collective`, `contexts_insufficient` ;
- `fusion_active` (contextes individuels dont le delta de capacité XI est non nul) ;
- `latest_created_at` ;
- un bloc `definitions` explicite pour chaque compteur.

Le frontend (`frontend/matchiq-unified.js`) affiche ces valeurs sans les recomposer : le total vient du backend, jamais d'une addition côté client.

### 2.2 Deux populations distinctes, jamais additionnées

| Population | Nature | Volume mesuré |
|---|---|---|
| Contextes persistés | `match_analysis_context`, écrits à chaque analyse de décision | 102 (2 individuels, 40 collectifs, 60 insuffisants) à 23:26 UTC |
| Rencontres examinées à la demande | audit de fusion, recalcul ponctuel | 80 rencontres |

Un contexte est créé lorsqu'une décision est calculée : le compteur progresse avec l'usage (100 → 102 pendant cette campagne). Cette croissance est réelle et documentée, elle n'est pas une incohérence. L'interface affiche l'horodatage de la dernière écriture pour rendre ce caractère dynamique visible.

### 2.3 Corrections apportées

1. **Libellés de tuiles faux** — « Joueurs avec minutes : 782 · Source publique FPL » attribuait à FPL un compteur qui provient de toutes les lignes de statistiques ; « Joueurs avec xG · Statistiques par rencontre » inversait la définition. Les deux sous-titres sont corrigés (`≥ 1 ligne de statistiques datée`, `Champ xG présent (FPL)`) et le nombre de profils réellement notés (461) est affiché dans la note de bas de tuile.
2. **`fixtures_with_player_stats` surévalué** — `backend/app/v2/player_registry.py` comptait `DISTINCT fixture_external_id`, ce qui additionnait 60 rencontres réellement rattachées et 63 agrégats FPL par journée sans correspondance de match (123 au total). Le compteur ne retient plus que les `fixture_key` non vides (60) et expose séparément `unresolved_gameweek_aggregates` (63) et `player_stat_rows_without_fixture` (3 993). Un test de non-régression couvre la séparation.
3. **Décisions : TTL de cache** — `frontend/matchiq-betting.js` demandait `/api/v3/decisions/upcoming?limit=8` sans TTL, ce qui pouvait déclencher un recalcul complet (~2,8 s) à chaque affichage. L'appel porte désormais `ttl_seconds=900`.
4. **Zéros inventés** — les tuiles affichaient `valeur || 0` : un compteur absent du backend devenait un `0` crédible. Le rendu affiche désormais `—` (inconnu) quand la valeur n'est pas fournie, et ne somme plus les modes pour reconstituer un total. Vérifié au navigateur : 782 / 674 / 22 / 2 / 40 / 60 / total 102, note 461, horodatage 2026-11-29 23:26 UTC.

### 2.4 Validation

- `backend/tests/test_unified_kpi_consistency.py` : 5 tests, dont l'égalité stricte entre `/api/v2/coverage` et les compteurs affichés.
- Vérification navigateur : 7 tuiles + total, valeurs identiques à l'API (782 / 674 / 22 / 2 / 40 / 60 / 102), aucune valeur `NaN`, `undefined` ou `null`.
- Après redémarrage du serveur, `/api/v2/coverage` expose bien `fixtures_with_player_stats = 60`, `unresolved_gameweek_aggregates = 63`, `player_stat_rows_without_fixture = 3 993` (bloc `players`), et la page unifiée affiche les mêmes chiffres.

---

## 3. Analyste IA

### 3.1 Séparation des étages

1. extraction des données MatchIQ ;
2. construction du contexte structuré ;
3. statistiques calculées par le backend ;
4. probabilités calculées par le backend ;
5. affirmations factuelles ;
6. génération LLM (expérimentale) ;
7. contrôle de traçabilité ;
8. publication, ou rejet suivi du repli déterministe.

Le LLM ne peut ni remplacer une valeur calculée, ni recalculer une probabilité, ni introduire une composition, une blessure, une statistique, une date ou une tendance absente du contexte. Le moindre écart déclenche le rejet et le repli.

### 3.2 Mode par défaut et garde-fous

- Mode par défaut : `deterministic`. Le LLM reste expérimental et non décisionnel.
- 10 règles de contrôle, 15 scénarios adversariaux réussis.
- 4 générations LLM observées : **1 acceptée**, **3 rejetées** (1 disponibilité inventée, 2 réponses tronquées). Taux de validation 0,25.
- Aucune réponse rejetée n'a été publiée (`rejected_answer_published = 0`).
- Le repli est protégé par un `except Exception` dans `/api/analyst/chat` : une panne du fournisseur LLM ne produit jamais de 500 ni de réponse vide.

### 3.3 Parcours de bout en bout

**Backend (services simulés, aucun message externe) :** `test_analyst_and_sources.py` (13 tests) + `test_analyst_traceability_guard.py` (15 tests) + `test_analyst_llm_form_counts.py`. Couverture : rapport déterministe complet, réponse inventée rejetée, repli servi, absence d'invention de composition/blessure/cote/date, repli actif même si le fournisseur lève une exception.

**Navigateur :** page `#page-assistant`, réponse `/api/analyst/chat` simulée par interception de `fetch`. Barre d'état observée : « Mode repli déterministe après rejet · réponse LLM rejetée : composition inventée » ; seule la réponse de repli est affichée ; zéro exception JavaScript. Aucun appel externe n'a été émis.

### 3.4 Performances

| Mesure | Valeur |
|---|---|
| Rapport déterministe froid | 6 874 ms |
| Rapport déterministe chaud | 4 898 ms / 4 842 ms |
| LLM (4 générations) | 6 985 – 29 820 ms |
| Contrôle de traçabilité | 0,4 – 3,3 ms |
| Repli déterministe | 0,04 – 0,085 ms |
| Taille du contexte sérialisé | 358 782 octets |

Le coût dominant est la construction du rapport (contexte + probabilités), pas la génération. La fiabilité reste prioritaire sur la vitesse : aucun cache de réponse n'a été introduit, puisque le rapport dépend de l'état des données au moment de la question.

---

## 4. Évaluation scientifique du moteur

### 4.1 Population

2 354 rencontres, du 2025-11-29 au 2026-11-29, exactement les mêmes pour les trois modèles comparés. Résultats réels : 1 032 victoires domicile, 594 nuls, 728 victoires extérieur.

### 4.2 Métriques

| Modèle | Accuracy | Brier | Log-loss | Macro-F1 | Balanced accuracy |
|---|---|---|---|---|---|
| Historique (legacy) | 0,49915 | 0,612919 | 1,023283 | 0,366811 | 0,425754 |
| Collectif | 0,516992 | 0,595299 | 0,997437 | 0,381658 | 0,443532 |
| Elo | 0,520816 | 0,599745 | 1,004298 | 0,383869 | 0,446035 |

### 4.3 Comparaisons appariées (3 000 bootstraps, unité = rencontre)

| Comparaison | Accuracy | Brier | Log-loss | Macro-F1 | Balanced acc. |
|---|---|---|---|---|---|
| Collectif vs historique | +0,017842 **[+0,002549 ; +0,032710]** | −0,017621 **[−0,024396 ; −0,011163]** | −0,025846 **[−0,035485 ; −0,016566]** | +0,014847 **[+0,001935 ; +0,027889]** | +0,017779 **[+0,003520 ; +0,031701]** |
| Collectif vs Elo | −0,003823 [−0,014868 ; +0,006797] | −0,004446 [−0,008768 ; +0,000066] | −0,006861 [−0,013544 ; +0,000124] | −0,002211 [−0,011453 ; +0,006654] | −0,002502 [−0,012774 ; +0,007368] |
| Historique vs Elo | −0,021665 **[−0,036119 ; −0,007222]** | +0,013174 **[+0,007144 ; +0,019415]** | +0,018986 **[+0,009782 ; +0,028579]** | −0,017058 **[−0,029819 ; −0,004598]** | −0,020281 **[−0,033940 ; −0,006683]** |

Le collectif **bat significativement le moteur historique** sur les cinq métriques. Il **ne démontre aucune supériorité sur Elo** : tous les intervalles contiennent zéro, et Elo devance le collectif sur l'accuracy, le macro-F1 et la balanced accuracy. La probabilité que le collectif soit meilleur sur le Brier reste 0,9733, insuffisante pour conclure.

### 4.4 Stabilité

Les dégradations locales du collectif face à Elo sont concentrées et documentées : Premier League (n = 346, Brier 0,630895 vs 0,628797), 3. Liga (n = 218, 0,616145 vs 0,608917), Eredivisie (n = 203, 0,597085 vs 0,590579), quartile d'écart Elo 3 (n = 588), et surtout les rencontres réellement terminées par un nul (n = 594, Brier 0,90598 vs 0,871014). Aucune généralisation d'une compétition à l'autre n'est faite ; les groupes sous 30 rencontres sont marqués `low_sample`.

### 4.5 Matchs nuls

| Mesure | Valeur |
|---|---|
| Nuls réels | 594 / 2 354 = 25,2336 % |
| Probabilité moyenne prédite | 23,7837 % |
| ECE du nul (10 bins) | 0,019752 |
| Brier du nul | 0,187913 |
| Log-loss du nul | 0,562942 |
| Nombre de fois où le nul est la classe la plus probable | 1 |

Le modèle est correctement calibré sur le nul tout en le désignant rarement comme classe majoritaire : c'est le comportement attendu, et aucun forçage n'a été introduit. Dixon-Coles est actif avec un rho estimé par maximum de vraisemblance borné [−0,20 ; 0,20] (médiane −0,04, 19 valeurs distinctes sur la population) ; le terme correctif reste modeste.

### 4.6 Calibration

Identity reste le calibrateur déployé. Platt avait été retenu sur la validation interne mais n'a pas amélioré le test tenu à l'écart ; aucun calibrateur n'est déployé sans gain confirmé hors échantillon. Aucun marché n'atteint aujourd'hui le statut `value_eligible`.

---

## 5. Intelligence individuelle

### 5.1 Populations réelles

| Compteur | Valeur | Définition |
|---|---|---|
| Joueurs recensés | 2 770 | table `players` |
| Joueurs avec au moins une ligne de statistiques | 782 | `player_match_stats` |
| Joueurs avec minutes | 782 | champ `minutes` présent |
| Joueurs avec xG | 674 | champ `expected_goals` (FPL) |
| Profils notés | 461 | `player_ratings` |
| Lignes de statistiques | 8 020 | `player_match_stats` |
| Rencontres rattachées avec stats | 60 | `fixture_key` non vide |
| Agrégats FPL par journée non rattachés | 63 | hors couverture par match |
| Lignes de stats sans rencontre | 3 993 | FPL par journée |
| Joueurs rattachés à un club | 713 | `canonical_team_id` |
| Équipes avec effectif | 22 | — |
| Appartenances joueur–club | 2 595 (714 confirmées) | `player_team_memberships` |
| Compositions officielles | 0 | `lineups` |
| Événements de disponibilité | 18 | `availability_events` |

**Correction de définition.** Le rapport antérieur annonçait « 461 profils avec minutes » : 461 est le nombre de profils **notés**, pas le nombre de joueurs disposant d'une ligne avec minutes (782). Les deux notions sont désormais nommées séparément dans l'API et dans l'interface. De même, `fixtures_with_player_stats` ne compte plus les agrégats FPL comme des rencontres.

### 5.2 Qualité

La qualité d'un profil est décomposée et affichée séparément : confiance d'identité, qualité de la source, complétude, fiabilité de l'échantillon, fraîcheur, comparabilité. La note 0,9 de FPL est une qualité de source : elle ne certifie pas la représentativité d'un joueur ayant peu de minutes. Les indicateurs sont normalisés par 90 minutes, ajustés au poste, et les petits échantillons sont régularisés — le classement ne récompense pas mécaniquement le temps de jeu cumulé.

### 5.3 Couverture des rencontres futures

Chaque analyse expose : joueurs identifiés, joueurs avec statistiques, qualité des profils, minutes disponibles, composition officielle ou non, composition probable ou non, absences connues ou inconnues, et mode réellement utilisé. Une rencontre pauvre en données individuelles est traitée en mode collectif seul, sans invention de composition.

### 5.4 Historique prospectif

Aucune donnée n'est utilisée rétroactivement. Les lignes de statistiques sont horodatées (`observed_at`, `captured_at`) et les calculs as-of filtrent sur ces dates ; les prédictions antérieures ne sont jamais réécrites.

---

## 6. Fusion joueurs + équipes

### 6.1 Deux populations à réconcilier

| Source | Population | Modes |
|---|---|---|
| Audit de fusion (`player_fusion_evaluation.json`) | 80 rencontres choisies | 35 `individual_collective`, 35 `collective_only`, 10 `insufficient_data` |
| Contextes persistés (`match_analysis_context`) | 102 lignes au moment de la mesure | 2 `individual_collective`, 40 `collective_only`, 60 `insufficient_data` |

Ces deux populations ne se comparent pas et ne s'additionnent pas. L'audit examine un échantillon destiné à mesurer l'effet de la fusion ; l'interface compte les contextes réellement enregistrés, qui augmentent à chaque analyse.

### 6.2 Résultat

- 32 fusions actives / 48 inactives sur les 80 rencontres auditées.
- 35 rencontres disposent d'un XI probable complet, 50 de joueurs disponibles, 80 du modèle collectif seul.
- 0 composition officielle : la couverture individuelle historique est nulle sur le backtest.
- Aucun double comptage détecté dans le calcul du delta (le collectif est calculé avant application du XI).

**Conclusion : aucun gain de fusion n'est démontré.** La fusion reste active là où un XI probable complet existe, et n'est jamais présentée comme supérieure au collectif. Son évaluation hors échantillon exige des compositions et des rencontres futures réglées.

---

## 7. Match en Direct

### 7.1 Audit

L'éditeur est ACTIVAWEB SAS (RCS Paris 508 334 653). Les conditions d'utilisation réservent la reproduction des contenus et n'autorisent ni l'extraction automatisée ni la réutilisation. Aucune API publique, aucun flux partenaire et aucune licence de données ne sont proposés. L'audit couvre 12 catégories (calendriers, résultats, scores live, compétitions, classements, statistiques collectives, confrontations, forme, compositions, événements, statistiques joueurs, cotes) : **BLOQUÉ PAR L'AUTORISATION**.

### 7.2 Connecteur préparé, désactivé

`backend/app/matchendirect_provider.py` implémente : `describe()`, `authorization_state()`, `record_authorization()`, `normalize_fixture()` (normalisation stricte, rejet des champs incohérents), `quality_report()`, `ingest()` idempotent, historisation des conflits de score sans écrasement, et l'exception `AuthorizationMissing`.

Aucune fonction ne fait d'accès réseau. Toute ingestion exige une ligne valide dans `provider_authorizations` (table additive créée, 0 ligne). L'état est exposé dans `GET /api/sources/matchendirect/status` et dans `/api/sources/status` (`disabled_pending_authorization`), et affiché dans la page Sources.

13 tests couvrent : refus sans autorisation, autorisation expirée, normalisation stricte, idempotence, conflit non écrasé, rapport de qualité.

### 7.3 Demande officielle

`docs/matchiq-v4/matchendirect-request-draft.md` précise la collecte envisagée, le stockage, la normalisation, l'exploitation statistique, l'historisation, la fréquence, l'affichage et les conditions commerciales. **Le document n'a pas été envoyé.**

---

## 8. Orchestrateur et maîtrise des quotas

### 8.1 Correctif mesuré

Le 29/11 à 23:15 UTC, la tâche `odds` a consommé les 20 requêtes locales API-Football de la journée ; `availability` s'est ensuite arrêtée sur plafond atteint. Cause : un budget global consommable par une seule tâche.

Correctif (`scripts/matchiq_v3_automation.py`) :

- `API_LOCAL_DAILY_CAP = 20`, `API_DAILY_RESERVE = 5` ;
- `TASK_BUDGET = {"odds": 8, "availability": 6}` ;
- `_api_football_budget()` consulté **avant** chaque appel ;
- `odds` dimensionne son nombre de rencontres (`min(3, allowance // 5)`) et s'arrête si le budget est insuffisant ;
- une tâche sans budget renvoie `skipped` **sans aucune requête réseau**.

Vérification : deux exécutions `--apply` ont renvoyé `skipped` sans appel, compteur inchangé. 5 tests dédiés.

### 8.2 État des quotas

| Source | Quota local | Utilisé | Restant |
|---|---|---|---|
| API-Football | 20 / jour | 20 | 70 côté fournisseur |
| KickoffAPI | 80 | 80 | 0 |

### 8.3 Économies réellement mesurées

- lectures SQLite avant appel : les rejeux `fixtures` et `results` ont servi 100 % des rencontres depuis la base (`skipped` / `nothing_to_do`, aucun appel) ;
- cache de décisions : lectures p95 20,8 ms contre 2 785,9 ms lorsqu'un recalcul tombe dans l'échantillon ; 9 entrées en cache ;
- budget par tâche : empêche l'épuisement par une seule tâche.

Non mesuré : le coût monétaire évité (aucun tarif contractuel connu) et les appels économisés côté KickoffAPI (compteur saturé).

### 8.4 Matrice de priorités

Les priorités sont définies **par catégorie**, pas par fournisseur : résultats → API-Football puis ESPN puis base locale ; calendrier → base locale d'abord ; classements → classements officiels enregistrés puis SportAPI ; compositions → aucun fournisseur autorisé (mode collectif seul) ; cotes → API-Football puis saisie Winamax manuelle, sinon `NO ODDS` ; événements live → aucun.

---

## 9. Betting Intelligence et gestion du risque

### 9.1 Garde-fous vérifiés (16 cas)

Cote absente → `no_odds` ; données insuffisantes → `avoid` ; probabilité trop faible → `avoid` ; espérance négative → `no_value` ; cote périmée → `no_value` ; marge absente → `no_value` ; calibration non validée → `value_unconfirmed` ; et les cas de sensibilité, d'incertitude et de qualité de données. Tous produisent la décision attendue.

### 9.2 Observation live

Page Betting Intelligence, 8 rencontres évaluées : **0 candidat valeur**, 1 à surveiller, 3 sans sélection conseillée. Les marchés sans cote sont affichés `NO ODDS` / `AVOID`, jamais comme valeur. Une cote périmée ne produit jamais de décision actuelle.

### 9.3 Capital

Kelly plafonné à 5 % (v3) et 25 % de Kelly appliqué en v4, risque maximal par sélection 2 %, risque total 10 %, alerte drawdown 20 %. Aucune exécution automatique : la saisie Winamax reste manuelle. Les corrélations entre sélections d'un même match ne sont pas modélisées et ne doivent pas être additionnées comme indépendantes.

### 9.4 CLV et ROI

| Élément | Valeur |
|---|---|
| Snapshots de cotes | 2 518 |
| Rencontres couvertes | 20 |
| Bookmakers | 9 |
| Cotes réellement prises | 0 |
| Tickets simulés | 0 |
| Rencontres avec clôture confirmée | 1 (95 séries confirmées, 306 trop éloignées, 1 394 indisponibles) |

La clôture n'est pas un `kind` stocké : elle est détectée par la règle « ≤ 90 minutes avant le coup d'envoi ». Sans cote prise, **la CLV et le ROI restent non mesurables**, et aucune marge n'est reconstituée en mélangeant des issues prises à des heures différentes.

---

## 10. Journal prospectif

| Élément | Valeur |
|---|---|
| Prédictions live (`is_backtest = 0`) | 42 |
| Réglées | 0 |
| En attente | 42 |
| Dont coup d'envoi futur | 6 |
| Prédictions de backtest | 14 916 |
| Lignes de règlement (backtest) | 14 502 |

Chaque prédiction conserve à sa création : rencontre, compétition, équipes, coup d'envoi, marché, sélection, probabilité brute et calibrée, intervalle, cote équitable, version de modèle, mode, couverture, cutoff des entrées et date de création. Aucune route ne met à jour `predictions` ; le règlement écrit uniquement dans `prediction_outcomes`.

**Aucune métrique prospective n'est calculable aujourd'hui** : le tableau de bord affiche `INDISPONIBLE` plutôt qu'un chiffre. Seuil fixé à 200 rencontres réglées avant toute conclusion, avec intervalles de confiance appariés.

---

## 11. Performances API

| Route | Mode | Valeur |
|---|---|---|
| `/api/v3/decisions/upcoming?refresh=true` | calcul froid | 5 564,5 ms |
| `/api/v3/decisions/upcoming` | lecture cache (n = 20) | p50 19,8 ms · p95 20,8 ms · p99 21,6 ms |
| `/api/recommendations/bets` | calcul froid | 44 116,2 ms |
| `/api/recommendations/bets` | lecture cache (n = 10) | p50 10,3 ms · p95 11,2 ms |
| `/api/v4/health` | lecture (n = 10) | p95 96,2 ms |
| `/api/v4/odds/movement/{id}` | lecture (n = 10) | p95 18,1 ms |

La référence de 2,05 s de p95 HTTP n'est pas reproduite dans cet échantillon : un recalcul complet de décisions y tombe, portant le p95 à 2 785,9 ms. **Les lectures de cache ne régressent pas** (20,8 ms), et le coût observé est celui d'un premier calcul, non d'une régression de lecture. Le préchauffage (`scripts/matchiq_v4_warm_cache.py --limit 8 --ttl 900`) et l'appel frontend avec `ttl_seconds=900` réduisent l'exposition à ce coût.

Un recalcul de `/api/recommendations/bets` reste très coûteux (44 s). Il est servi par cache ensuite (11 ms), mais un premier appel depuis l'interface est perceptible : c'est le principal chantier de performance restant.

---

## 12. Automatisations

| Tâche | Fréquence | Statut |
|---|---|---|
| `fixtures` | `30 5 * * *` | installée, conforme |
| `results` | `0 6 * * *` | installée, conforme |
| `standings` | `0 7 * * *` | installée, conforme |
| `odds` | `15 */6 * * *` | installée, conforme, budget 8 |
| `availability` | `45 */3 * * *` | installée, conforme, budget 6 |
| `links` | `30 4 * * 1` | installée, conforme |

Dernier passage observé : `odds` et `availability` en `skipped`, sans appel réseau. Idempotence vérifiée sur les rejeux de classification, d'escalade de conflits et de quarantaine de scores futurs. Non vérifié : reprise après interruption au milieu d'une tâche réseau, et accès concurrent de deux tâches sur la même table.

Le cron dépend de WSL et du PC allumé : **ce n'est pas un service 24/7**. Aucune infrastructure hébergée n'a été créée.

---

## 13. Sécurité et cohérence

- Aucun secret dans le dépôt : les clés fournisseur restent côté serveur, lues depuis l'environnement ; le frontend n'en voit aucune.
- Erreurs fournisseur : timeout, réponse vide, réponse malformée, quota épuisé et données périmées sont traités et affichés ; `/api/analyst/chat` ne renvoie jamais de 500.
- SQL : requêtes paramétrées, aucune concaténation de valeur utilisateur.
- Concurrence : SQLite en WAL, écritures courtes ; les recalculs ne sont pas parallélisés.
- Identités : aucune fusion par ressemblance de nom ; 812 alias pointent vers plusieurs équipes et restent ouverts, 2 057 joueurs sans club canonique, 44 doublons de libellé sans clé.
- Sources de vérité : `teams`/`team_aliases` (équipes), `players`/`player_external_ids` (joueurs), `matches`/`historical_matches` (rencontres et résultats), `predictions` (probabilités), `matchiq_odds_snapshots` (cotes), `matchiq_decision_cache` (décisions), `match_analysis_context` (versions d'analyse), `prediction_outcomes` (résultats prospectifs).

---

## 14. Validation du frontend

12 pages principales, naviguées par clic réel dans Chromium local sur `http://127.0.0.1:8013/` :

Dashboard, Match Center, Analyse avancée, Analyste IA, Cotes & Value, Betting Intelligence, Classements, Tactique & joueurs, Intelligence unifiée, Laboratoire, Paris simulés, Sources.

Résultats : toutes les pages se rendent, aucun `NaN`/`undefined`/`[object Object]`, aucune exception JavaScript. Une seule anomalie réseau : `GET /api/rankings/sportapi/standings?competition_id=9` → 404, suivie du repli `official-standings` → 200 ; le navigateur journalise le 404 malgré la gestion applicative. Les sous-vues Contexte/limites, Analyse individuelle et Cotes détaillées sont incluses dans ces pages.

Non vérifié : rendu multi-tailles d'écran, accessibilité (contraste, navigation clavier), parcours LLM réel avec Ollama.

---

## 15. Tests et intégrité

| Contrôle | Résultat |
|---|---|
| `pytest backend/tests -q` | **641 passed**, 0 failed, 0 skipped, 1 warning, 7,77 s |
| `compileall backend scripts` | exit 0 |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | 0 violation |
| `git diff --check` | propre |

Le warning est une `DeprecationWarning` de `starlette.testclient` (alias `anyio.abc.BlockingPortal`), sans effet sur les tests.

Suites ciblées : KPI unifiés 5, garde de traçabilité 15, analyste et sources 13, connecteur Match en Direct 13, budget scheduler 5, qualité des profils 6 (dont le nouveau test de séparation rencontres/agrégats FPL).

Aucun test n'a été supprimé, ignoré ou rendu plus permissif.

---

## 16. Blocages restants et plans

| Domaine | Statut | Blocage | Plan |
|---|---|---|---|
| Fusion | BLOQUÉ PAR LES DONNÉES | 0 composition officielle, couverture individuelle historique nulle | ingérer les compositions dès qu'un fournisseur autorisé les expose, puis évaluer sur les rencontres futures réglées |
| CLV / ROI | BLOQUÉ PAR LES DONNÉES | 0 cote réellement prise, 0 ticket simulé | saisir la cote Winamax au moment de la décision et conserver la clôture |
| Journal prospectif | BLOQUÉ PAR LES DONNÉES | 0 prédiction live réglée | attendre le règlement des 42 prédictions, seuil de 200 avant conclusion |
| Match en Direct | BLOQUÉ PAR L'AUTORISATION | aucune autorisation écrite de l'éditeur | envoyer la demande après validation utilisateur, ne rien collecter avant accord |
| Quotas | BLOQUÉ PAR LE FOURNISSEUR | API-Football 20/20 local, KickoffAPI 80/80 | attendre la réinitialisation ; le budget par tâche empêche l'épuisement par une seule tâche |
| Compositions / absences | BLOQUÉ PAR LES DONNÉES | `lineups` = 0, `availability_events` = 18 | aucune source autorisée ne les fournit aujourd'hui |
| Conditions d'utilisation | PARTIELLEMENT VALIDÉ | ESPN, API-Football, KickoffAPI, StrikerAPI non figées | révision juridique avant tout usage étendu |

---

## 17. Références

| Section | Fichier |
|---|---|
| Porte qualité | `reports/matchiq_v4/final_quality_gate.json` |
| Qualité des données | `reports/matchiq_v4/data_quality_final.json` |
| Benchmark | `reports/matchiq_v4/model_benchmark_final.json` |
| Matchs nuls | `reports/matchiq_v4/model_draw_analysis_final.json` |
| Joueurs | `reports/matchiq_v4/player_intelligence_final.json` |
| Fusion | `reports/matchiq_v4/player_fusion_final.json` |
| Analyste IA | `reports/matchiq_v4/ai_analyst_final.json` |
| Décisions | `reports/matchiq_v4/decision_integrity_final.json` |
| Cotes / CLV | `reports/matchiq_v4/odds_clv_final.json` |
| Prospectif | `reports/matchiq_v4/prospective_tracking_final.json` |
| API | `reports/matchiq_v4/api_performance_final.json` |
| Sources | `reports/matchiq_v4/source_policy_final.json` |
| Match en Direct | `reports/matchiq_v4/matchendirect_authorization_audit.json` |
| Scheduler | `reports/matchiq_v4/scheduler_final.json` |
| Frontend | `reports/matchiq_v4/frontend_validation_final.json` |
| Tests | `reports/matchiq_v4/test_results_final.json` |
