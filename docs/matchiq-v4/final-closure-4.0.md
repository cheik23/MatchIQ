# MatchIQ 4.0 — clôture opérationnelle et scientifique

**Date de clôture :** 30 novembre 2026 (mesures entre 00:15 et 01:55 UTC)
**Périmètre :** huit axes de finalisation, sans reconstruction du projet.
**Règle :** chaque chiffre provient d'un rapport de `reports/matchiq_v4/` ou d'une requête exécutée pendant la campagne. Aucun chiffre n'est estimé.

> Aucune donnée historique supprimée, aucune prédiction réécrite, aucune identité fusionnée, aucun appel payant, aucun pari, aucun déploiement, aucun commit. Match en Direct n'a fait l'objet d'aucun travail.

---

## 1. État du dépôt et de la base

| Élément | Valeur mesurée |
|---|---|
| Branche / HEAD | `main` / `6f4b1f0` |
| Entrées de travail | 241 (150 non suivies, 64 ajoutées, 15 ajoutées-modifiées, 6 modifiées, 6 modifiées puis modifiées) |
| Base | `backend/matchiq.sqlite3`, 545,6 Mo, WAL |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | 0 violation |
| Tables / index | 61 / 84 |
| Pages | 133 197 × 4 096 octets |
| Sauvegardes | 5 fichiers datés (27/10 et 28/11) conservés |
| Serveur | `uvicorn 127.0.0.1:8013` (PID 2160554), `/health` 200 |

Aucune opération de schéma n'a été nécessaire : toutes les écritures de la campagne sont additives (prédictions, règlements, caches, checkpoints).

---

## 2. Risque, Kelly et exposition

### 2.1 Ce que valaient réellement les 25 %

`backend/app/v4/risk.py` appliquait `min(2 %, 0,25 × Kelly)` : les 25 % étaient bien une **fraction de Kelly**, pas une fraction de bankroll. Le calcul restait néanmoins un simple calculateur : aucun verrou n'empêchait un appel direct de produire une mise sur un marché `avoid`.

### 2.2 Politique unique, explicite

| Paramètre | Valeur | Sens |
|---|---|---|
| `kelly_fraction` | 0,25 | part du Kelly complet appliquée |
| `max_stake_fraction` | 0,02 | plafond dur par sélection |
| `max_match_exposure_fraction` | 0,02 | exposition cumulée sur une rencontre |
| `max_portfolio_exposure_fraction` | 0,10 | somme des mises risquées |
| `min_edge_percent` | 3,0 | EV minimale |
| `require_fresh_odds` | vrai | une cote périmée ne produit rien |
| `require_value_eligible` | vrai | calibration hors échantillon exigée |
| `execution` | `manual_only` | aucune exécution automatique |

### 2.3 Ordre de calcul et plafonds

Marché → probabilité → cote → éligibilité → Kelly complet → fraction → plafond par sélection → capacité de la rencontre → capacité du portefeuille → montant final. Les montants sont arrondis **vers le bas** au centime : un plafond ne peut jamais être franchi par arrondi.

Exemples vérifiés (bankroll 1 000 €) :

| Cas | Kelly complet | 25 % Kelly | Mise finale | Raison |
|---|---|---|---|---|
| p = 0,55 ; cote 2,10 | 14,091 % | 3,523 % | **20,00 €** | plafond 2 % atteint avant Kelly |
| p = 0,60 ; cote 3,00 | 40,000 % | 10,000 % | **20,00 €** | plafond 2 % |
| p = 0,50 ; cote 2,00 | 0 % | 0 % | 0 € | EV nulle |
| p = 0,55 ; cote 2,10 ; 12 € déjà exposés sur le match | 14,091 % | 3,523 % | **8,00 €** | capacité restante de la rencontre |
| p = 0,60 ; cote 2,20 ; 93 € déjà exposés | — | — | **7,00 €** | capacité restante du portefeuille |

### 2.4 Verrou de recommandation

`recommendation_allowed` n'est vrai que si **toutes** les conditions sont réunies : décision `value_candidate`, cote fraîche, valeur éligible, et mathématiques autorisées. Les verdicts `avoid`, `no_value`, `no_odds`, `value_unconfirmed`, `watch` et l'absence de verdict (`unspecified`) bloquent la recommandation, avec le motif explicite. La route `/api/v4/risk/stake` est donc un calculateur, jamais un contournement du moteur.

### 2.5 Corrélation

Aucune matrice de corrélation n'est inventée. Les sélections d'une même rencontre sont **regroupées** et leur somme est plafonnée à 2 % de bankroll ; une exposition par compétition est exposée pour information. Un portefeuille de six mises de 16 € est accepté (9,6 %), sept mises sont refusées.

**Tests :** 18 tests dédiés (`backend/tests/test_risk_policy_v4.py`), plus les tests v4 existants inchangés : 30 tests passants sur le périmètre risque.

---

## 3. Betting Intelligence : de 43 s à 12,4 s (et 1,6 s borné)

### 3.1 Cause réelle

La lenteur ne venait ni de SQLite ni du modèle : `dedupe_upcoming_matches` comparait chaque rencontre à **toutes** celles déjà conservées. Sur 3 004 rencontres : **183,4 s** pour cette seule fonction.

### 3.2 Optimisations appliquées

| Changement | Fichier | Effet mesuré |
|---|---|---|
| Index des candidats par identité (famille, domicile, extérieur) | `match_identity.py` | 183,4 s → **0,21 s**, résultat identique (2 945 conservées, 59 doublons) |
| Index as-of par famille + dichotomie | `recommendation_service.py`, `main.py` | **0 écart** sur 400 rencontres comparées à l'ancien filtre |
| Mémoïsation de `_text_key`, `_date`, `canonical_team` | `prediction_engine.py`, `historical_quality_audit.py` | 192 ms → **75,6 ms** par prédiction |
| Cache de fitting par compétition | `team_intelligence.py` | plus de refit de la même ligue par rencontre |
| Historique préfiltré par famille dans les décisions | `decisions.py` | décisions à froid 5 564 → **4 411 ms** |
| `depth=fast` + portée explicite | `main.py` | premier calcul borné : **1 629 ms** |

### 3.3 Mesures HTTP (serveur unique, base réelle)

| Route | Mode | Temps |
|---|---|---|
| `/api/v3/decisions/upcoming?limit=8&refresh=true` | froid | **4 411 ms** |
| `/api/v3/decisions/upcoming?limit=8` | cache | **27 ms** |
| `/api/recommendations/bets?...&depth=fast&refresh=true` | froid borné | **1 629 ms** |
| `/api/recommendations/bets?...&depth=fast` | cache | **8 ms** |
| `/api/recommendations/bets?...&depth=full&refresh=true` | froid complet | **12 399 ms** |
| `/api/v4/risk/stake` | calcul | **2 ms** |

### 3.4 Non-régression

Comparaison de payload avant/après sur la même population : `counts`, `recommendations`, `prediction_only` et `no_value` **identiques**. Aucune probabilité, aucun marché, aucune EV n'a changé.

### 3.5 Portée et limite

`depth=full` calcule les 650 rencontres de la fenêtre (485 prédictions). `depth=fast` calcule les rencontres avec cote (2) plus les 30 plus proches sans cote, et **déclare** les 618 autres hors portée. La cible de 5 s est atteinte en mode borné (1,63 s), pas en mode complet (12,4 s) : le plafond est le coût du modèle, environ 25 ms par rencontre sur ~1 500 lignes d'historique.

---

## 4. Scheduler : budget atomique et reprise

### 4.1 Huit tâches

`fixtures` (05:30), `results` (06:00), `standings` (07:00), `odds` (toutes les 6 h, budget 8), `availability` (toutes les 3 h, budget 6), `links` (lundi 04:30), **`prospective` (05:45, ajoutée)** et **`settle` (06:15, ajoutée)**.

### 4.2 Budget partagé

Plafond local 20/jour, réserve 5, budgets par tâche 8 et 6. La réservation est écrite **sous verrou `fcntl`** dans `usage_<jour>.json` puis libérée en fin de tâche ; les compteurs distinguent `requests_used`, `reserved`, `usable`. Un appel bloqué avant le réseau n'est jamais compté comme appel effectué. Test : deux tâches ne peuvent pas prendre ensemble le dernier budget (18 + 6 → 18 et 2 ; une troisième obtient 0).

### 4.3 Reprise

- Verrou de tâche avec PID : un verrou d'un processus mort est repris **immédiatement** (avant : jusqu'à 6 h d'attente).
- Checkpoint journalier `.matchiq-state/<tâche>-<jour>.json`, écriture atomique (tmp + replace).
- `availability` : une rencontre déjà enregistrée n'est ni refetchée ni dupliquée (2ᵉ exécution = 0 requête).
- `prospective` : 2ᵉ exécution = 0 ligne écrite.
- Une exception laisse toujours le verrou libéré et un rapport `error` horodaté.

**Tests :** 15 tests (`test_scheduler_recovery.py` + `test_scheduler_budget.py`), tous passants, sans réseau.

### 4.4 Disponibilité

Le scheduler tourne via cron WSL : il ne fonctionne que si le PC et WSL sont actifs. Aucun service 24/7 n'est installé, et rien ne le prétend.

---

## 5. Analyste IA : Ollama réellement testé

### 5.1 État réel

Ollama répond sur `127.0.0.1:11434`, `qwen3:14b` est présent et disponible. Aucun modèle téléchargé, aucun appel externe.

### 5.2 Deux générations réelles

| Appel | Mode demandé | Résultat | Motif | Durée HTTP |
|---|---|---|---|---|
| 1 | déterministe | déterministe | aucun LLM appelé | 2 658 ms |
| 2 | LLM | **repli** | disponibilité inventée (fait attribué) | 26 955 ms |
| 3 | LLM (question bornée date + 1X2) | **repli** | réponse tronquée | 5 202 ms |

**0 réponse acceptée sur 2 générations**, 2 rejets, 2 replis servis, **0 texte rejeté publié**. Le contrôle de traçabilité (10 règles) a fait son travail : les deux réponses contenaient une information non prouvée ou incomplète.

### 5.3 Conclusion

Le LLM local répond mais n'est pas fiable : il reste expérimental, non décisionnel, et le mode déterministe demeure le mode par défaut. Le repli automatique fonctionne de bout en bout et ne publie jamais la réponse rejetée. Aucun feu vert n'est donné au mode « LLM validé ».

---

## 6. Interface : responsive et accessibilité

### 6.1 Responsive

12 pages × 4 tailles (1440×900, 768×1024, 390×844, 360×640) : **0 débordement horizontal**, **0 cible tactile < 24 px**, tableaux contenus dans des conteneurs à défilement. Non testé : 1024 et 1920 px, appareil physique.

### 6.2 Accessibilité — corrections appliquées

| Constat | Correction |
|---|---|
| pas de repère `main` | `<main id="contenu">` autour des 12 pages |
| pas de lien d'évitement | « Aller au contenu principal » visible au focus |
| 11 champs sans nom accessible | `aria-label` sur les filtres Match Center, le mode de chat, les sélecteurs StatsBomb et API-Football |
| structure de titres incohérente | 1 seul `h1` par page (12/12), titres de panneaux en `h2` |
| 0 bouton sans nom, 0 image sans `alt`, règles `:focus` présentes | conservés |

Après correction : **0 champ sans nom accessible**, **1 h1 par page**. Non audité : contraste élément par élément, piège de focus de la modale, audit automatisé WCAG, lecteurs d'écran. Aucune conformité complète n'est revendiquée.

### 6.3 Console

Une seule anomalie réseau : `GET /api/rankings/sportapi/standings?competition_id=9` → 404 attendu, suivi du repli `official-standings` → 200. Aucune exception JavaScript.

---

## 7. Suivi prospectif

### 7.1 Mécanisme

Le journal existant est réutilisé (aucun second journal) : `predictions` (live, `is_backtest=0`), `prediction_outcomes`, `record_predictions`, `settle_all_finished`. Deux tâches locales ajoutées : `prospective` (capture avant match) et `settle` (règlement avec les résultats locaux), toutes deux sans réseau.

Garanties vérifiées : refus d'écriture après coup d'envoi, aucune mise à jour d'une prédiction, clé `(fixture_key, market, model_version, is_backtest)` + `INSERT OR IGNORE`, règlement idempotent, backtest toujours séparé.

### 7.2 Cohorte au 30/11 01:55 UTC

| Indicateur | Valeur |
|---|---|
| Lignes de prédiction live | **78** (42 avant la campagne, +36) |
| Rencontres couvertes | **13** |
| Réglées | **0** |
| En attente | 13, dont 6 dont le coup d'envoi est passé (résultat pas encore collecté) |
| Prédictions de backtest | 14 916 |
| Seuil avant conclusion | 200 rencontres |
| Avancement | 6,5 % |

Capture du jour : 10 rencontres examinées, 7 enregistrées, 36 lignes, 3 ignorées faute d'historique suffisant ; relance immédiate : **0 ligne** (idempotence).

Aucune métrique prospective n'est calculable : `brier`, `log-loss`, `accuracy` et `ECE` restent `INDISPONIBLE`.

---

## 8. Cotes, CLV et ROI

2 518 snapshots, 20 rencontres, 9 bookmakers, 1 clôture confirmée (95 séries confirmées, 306 trop éloignées, 1 394 indisponibles), **0 cote réellement prise**, **0 ticket simulé**. La clôture reste détectée par la règle « ≤ 90 min avant le coup d'envoi », pas par un `kind` stocké. CLV et ROI restent **non mesurables** ; aucun chiffre n'est fabriqué.

---

## 9. Sources et quotas

API-Football : plafond local 20, 20 utilisés aujourd'hui, 70 restants côté fournisseur, réserve 5. KickoffAPI : 80/80. Les priorités sont définies **par catégorie** (résultats, calendriers, classements, cotes, compositions, absences, live). Match en Direct reste désactivé, sans requête, hors périmètre de cette campagne.

---

## 10. Tests, intégrité, git

| Contrôle | Résultat |
|---|---|
| `pytest backend/tests -q` | **669 passed**, 0 échec, 0 ignoré, 1 warning, 26,04 s |
| `compileall backend scripts` | exit 0 |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | 0 |
| `git diff --check` | propre |
| Prédictions live créées après le coup d'envoi | 0 |
| Groupes de prédictions live dupliqués | 0 |

Nouveaux tests de la campagne : 18 (risque), 15 (reprise/budget scheduler), soit +28 par rapport aux 641 précédents.

---

## 11. Blocages restants

| Domaine | Cause | Conséquence | Solution |
|---|---|---|---|
| Métriques prospectives | 0 rencontre prédite terminée | aucune métrique, aucun jugement | laisser tourner `prospective` + `settle`, atteindre 200 rencontres |
| CLV / ROI | aucune cote réellement prise | rentabilité inconnue | saisir la cote Winamax à la décision, conserver la clôture |
| Calibration exploitable | aucun marché `value_eligible` | aucune value publiée | accumuler les prédictions live réglées puis réévaluer hors échantillon |
| Calcul complet bets | coût du modèle (~25 ms/rencontre) | 12,4 s à froid | pré-calcul par le scheduler, ou usage du mode borné |
| Accessibilité complète | audit automatisé non lancé | conformité inconnue | audit axe/Lighthouse dédié |
| Hébergement | dépendance PC + WSL | pas de 24/7 | VPS ou plateforme serverless, migration non réalisée |

---

## 12. Références

`risk_kelly_final`, `betting_performance_final`, `scheduler_recovery_final`, `ollama_live_validation`, `ai_analyst_factuality_final`, `frontend_responsive_audit`, `frontend_accessibility_audit`, `prospective_tracking_audit`, `prospective_cohort_status`, `prediction_integrity_final`, `odds_clv_status_final`, `api_performance_closure`, `database_integrity_final`, `source_budget_final`, `infrastructure_readiness`, `final_quality_gate` — tous dans `reports/matchiq_v4/`.
