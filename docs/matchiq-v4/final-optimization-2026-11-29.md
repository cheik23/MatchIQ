# MatchIQ 4.0 — Consolidation de la phase finale

**Date :** 29 novembre 2026  
**Dépôt :** `~/MatchIQ`, branche `main`, HEAD `6f4b1f0`  
**Périmètre :** qualité 1X2, performances CPU, statistiques individuelles, Analyste IA, sources, grille de scores, tests.  
**Aucun commit, push, déploiement, appel payant ou suppression de données.**

La base principale a été sauvegardée avant les optimisations dans
`.tmp/matchiq.before-final-optimization.sqlite3` (484 Mo). Les rapports
antérieurs sont conservés ; les corrections de cette passe sont documentées
ci-dessous et dans les rapports datés de `reports/matchiq_v4/`.

## Statuts de la passe

| Phase | Statut | Lecture |
|---|---|---|
| 1 — Diagnostic du nul | **PARTIELLEMENT VALIDÉ** | Aucun biais marginal prouvé ; le nul reste très rarement argmax. Modèle conservé, aucun coefficient ajouté. |
| 2 — Comparaison des modèles | **PARTIELLEMENT VALIDÉ** | Le collectif bat significativement l'historique ; aucune supériorité démontrée sur Elo ; fusion non évaluable historiquement. |
| 3 — Performances CPU | **CORRIGÉ** | p95 HTTP 92,04 s → 2,05 s sur le même test 6×12. |
| 4 — Couverture individuelle | **PARTIELLEMENT VALIDÉ / BLOQUÉ PAR LES DONNÉES** | Nouvelles rencontres couvertes ; fusion historique toujours impossible. |
| 5 — Analyste IA | **PARTIELLEMENT VALIDÉ** | Rapport complet et fallback factuel validés ; LLM local rejeté pour non-traçabilité. |
| 6 — Sources et reproductibilité | **PARTIELLEMENT VALIDÉ** | Politique écrite ; conditions d'utilisation non toutes revues. |
| 7 — Grille et cohérence | **CORRIGÉ** | Libellé 24×24 (0–23) = 576 cellules ; calcul backend déjà correct. |
| 8 — Tests et rapport | **VALIDÉ** | 597 tests, compilation, intégrité SQLite, clés étrangères et `git diff --check`. |

---

## 1. Corrections effectuées

### 1.1 Moteur pré-match

- `_dedupe_historical_rows` ne déduplique plus que les lignes réellement
  utilisables (score présent, avant le coup d'envoi, même famille de
  compétition). Temps de déduplication : 1,8 s → 0,28–0,47 s.
- `load_relevant_historical_rows` ne transporte que les colonnes utiles et
  filtre par famille de compétition et cutoff avant la déduplication.
- Index `idx_historical_prediction_cover` ajouté sur la table historique.
- `TeamRegistry` et les référentiels sont partagés par empreinte de données,
  avec verrou ; les caches compétitions, historique, estimations et contexte
  sont bornés.
- `input_fingerprint` est recalculé à chaque requête. Un cache par
  `(path, PRAGMA data_version)` avait été introduit puis supprimé : sur une
  nouvelle connexion, `data_version` repart à 1 et une écriture externe
  pouvait être ignorée. Le test
  `backend/tests/test_input_fingerprint.py` couvre ce cas.
- Le rapport charge désormais deux jeux distincts :
  - l'échantillon de compétition filtré pour le modèle ;
  - l'historique toutes compétitions pour la forme descriptive récente.
  Cela restaure le contexte multi-compétitions sans réinjecter ces résultats
  dans le modèle.

### 1.2 Analyste IA

- Le contexte individuel, le XI probable, la couverture et les limites sont
  ajoutés au rapport.
- Le prompt reçoit un `fact_sheet` compact ; les dates de match individuelles
  du contexte récent sont retirées pour éviter qu'elles soient confondues avec
  le coup d'envoi.
- Un garde de traçabilité rejette une réponse LLM qui :
  - cite une date différente du coup d'envoi ;
  - donne des décomptes victoires/nuls/défaites absents des données ;
  - invente une blessure, une suspension ou une absence quand
    `availability=0` ;
  - invente une composition ou un système quand `lineups=0` ;
  - affirme une statistique tactique absente (possession, pressing,
    contre-attaque, corners) ;
  - est tronquée.
- En cas de rejet, l'API renvoie un fallback déterministe qui distingue les
  faits, les données manquantes et l'absence de recommandation de pari.
- Le fallback complet couvre forme, décomptes, probabilités non calibrées,
  XI probable et limites ; il ne présente jamais le XI comme officiel.

### 1.3 Grille et interface

- `frontend/index.html` affiche désormais « scores 0–N (M cellules) » au lieu
  de « N × N ».
- `docs/matchiq-v4/final-quality-gate.md` corrige 23×23 en
  **24×24 (scores 0 à 23), 576 cellules**.
- Le rapport historique `final_quality_gate.json` est conservé ; un champ
  `terminology_correction` y précise que le calcul était correct et que seul
  le libellé était faux.

---

## 2. Performances mesurées

Environnement : WSL local, un processus `uvicorn` sur `127.0.0.1:8020`,
SQLite local, même rencontre `espn-ita.1-401875019`, mêmes données.

| Mesure | Avant | Après |
|---|---:|---:|
| p95 HTTP, 6 workers × 12 requêtes | 92,0383 s | **2,0497 s** |
| Profil pipeline froid | — | **0,8266 s** |
| Profil pipeline chaud | — | **0,1636 s** |
| p50 séquentiel chaud | — | **0,1613 s** |
| p95 séquentiel chaud | — | **0,1668 s** |
| p99 séquentiel chaud | — | **0,1821 s** |
| CPU par prédiction séquentielle | — | **0,1626 s** |
| CPU serveur par requête HTTP | — | **0,4033 s** |
| Requêtes SQLite, froid / chaud | — | **28 / 23** |
| Lignes historiques chargées | 31 885 | **1 555** |
| Réduction p95 | — | **×44,9** |

Détail HTTP : 12 requêtes, 6 workers, débit 4,016 req/s, p50 1,476 s,
p95 2,050 s, p99 2,115 s, réponse 32 743 octets. La réponse de probabilité
est identique avant/après (`home_win=0,196759`, `draw=0,228477`,
`away_win=0,574764`).

Le pipeline chaud a légèrement augmenté par rapport à la mesure précédente
(0,164 s contre 0,098 s) parce que l'empreinte de données est désormais
recalculée à chaque requête. Ce coût est inclus dans les chiffres ci-dessus
et reste très inférieur au gain obtenu.

### Cache

Clés : match/cutoff, famille de compétition, empreinte des tables d'entrée,
version des paramètres et disponibilité des compositions/absences.
L'empreinte couvre `historical_matches`, `fixtures`, `player_match_stats`,
`players`, `player_team_memberships`, `availability_events`, `lineups`,
`teams` et `team_aliases`. Toute écriture invalide les calculs concernés.
Les caches sont par processus ; un redémarrage les vide. Aucune donnée
postérieure au cutoff n'entre dans une clé.

---

## 3. Améliorations réellement démontrées

### 3.1 Comparaison 1X2 sur 2 354 rencontres identiques

| Modèle | Accuracy | Brier | Log-loss | ECE | Macro-F1 | Balanced accuracy |
|---|---:|---:|---:|---:|---:|---:|
| Historique | 49,915 % | 0,612919 | 1,023283 | 0,014338 | 0,366811 | 0,425754 |
| Collectif | **51,699 %** | **0,595299** | **0,997437** | 0,013488 | **0,381658** | **0,443532** |
| Elo domicile | 52,082 % | 0,599745 | 1,004298 | 0,029536 | 0,383869 | 0,446035 |
| Fusion | — | — | — | — | — | — |

Bootstrap apparié, 3 000 tirages :

- **Collectif vs historique** : accuracy +1,7798 point, IC95
  [0,2974 ; 3,271] ; Brier +0,017649, IC95 [0,011128 ; 0,024409] ;
  log-loss +0,025868, IC95 [0,016525 ; 0,035658] ; macro-F1 +0,014762,
  IC95 [0,002100 ; 0,027389]. Ces gains sont significatifs. L'ECE ne
  l'est pas (IC incluant zéro).
- **Collectif vs Elo** : accuracy −0,3876 point, IC95
  [−1,4444 ; 0,6383] ; Brier +0,004445, IC95 [−0,000145 ; 0,008977] ;
  log-loss +0,006862, IC95 [−0,000067 ; 0,013868]. **Aucune supériorité
  statistiquement démontrée.**
- **Historique vs Elo** : Elo significativement meilleur, ce qui confirme
  que le gain du collectif vient du moteur de buts, pas d'un avantage
  marginal de forme.

La performance prédictive est séparée de la rentabilité : aucune cote
réellement prise, aucun ROI ni CLV ne sont calculés.

### 3.2 Match nul

- Fréquence réelle : domicile 43,84 %, nul **25,23 %**, extérieur 30,93 %
  (1 032 / 594 / 728).
- Probabilité moyenne du nul, modèle collectif : **23,78 %** ; médiane
  24,40 % ; p95 29,86 % ; p99 31,94 %.
- Le nul n'est argmax qu'**une seule fois** sur 2 354.
- Calibration du nul : 26–28 % prédit → 31,4 % réel (392 observations) ;
  28–30 % → 26,6 % (203) ; 30–32 % → 23,7 % (80).
- Lambdas moyens : 1,619 / 1,317 ; total 2,936 contre 2,831 buts réels.
- `rho` varie de −0,14 à 0,05 (19 valeurs, moyenne −0,03846) ; il n'est pas
  constant.
- Test « choisir le nul si proche du maximum » : aucun gain d'accuracy
  démontré (maximum observé 51,699 %).

**Conclusion :** le modèle n'est pas prouvé biaisé au point d'exiger une
correction arbitraire. Sa discrimination des nuls est faible et le classement
argmax est dominé par l'écart domicile/extérieur. Aucun coefficient n'a été
ajouté pour augmenter les nuls ; le modèle est conservé et la limite est
documentée.

---

## 4. Limites statistiques

- 2 354 rencontres, deux saisons principales (2025/26 et 2026/27) ; les
  sous-échantillons par compétition sont petits et les IC sont larges.
- Le nul a un support réel de 594 cas, mais seulement 1 prédiction argmax ;
  précision et rappel du nul sont structurellement proches de zéro.
- La comparaison Elo ne démontre pas que le collectif est meilleur ; elle
  interdit seulement de le présenter comme supérieur.
- La fusion individuelle/collective n'est pas démontrable sur l'historique :
  toutes les lignes du backtest ont `fusion_active=0` et
  `mode=collective_only`. Aucun gain de fusion n'est revendiqué.
- Aucune cote historique complète, aucun pari pris : pas de ROI, pas de CLV,
  pas de preuve de rentabilité.
- Les résultats par compétition/saison sont dans
  `model_comparison_final.json` et `prediction_performance_final.json` ; ils
  ne doivent pas être lus comme des preuves indépendantes.

---

## 5. Informations individuelles exploitables

### Données disponibles

- FPL : **7 910 lignes**, 3 520 lignes terminées avec minutes, **674 joueurs**
  identifiés, 20 équipes, 1 compétition, 60 fixtures ; collecte
  `2026-11-28T22:27–22:29Z`, `observed_at` présent, fiabilité 0,9.
- KickoffAPI : 110 lignes, `observed_at` absent, fiabilité nulle ; non
  utilisable pour un cutoff historique.
- **461 joueurs** ont des minutes terminées ; 286 ont ≥ 300 minutes et 186
  ont ≥ 600 minutes.
- 713 joueurs sont reliés à une équipe ; 0 orphelin d'identité.
- 3 883 lignes FPL n'ont pas de clé de fixture complète ; la traçabilité
  match par match reste partielle.

### Rencontres à venir

Sur 81 rencontres EPL/Serie A examinées :

- 35 en mode `individual_collective` ;
- 36 en `collective_only` ;
- 10 en `insufficient_data` ;
- `fusion_active` : 32 vrai, 49 faux.

La meilleure couverture observée est Chelsea–Crystal Palace
(`football-data-org:560665`) : 51 joueurs, 11+11 slots, mais 0 composition
officielle et 0 disponibilité vérifiée.

### Limites

- Aucune composition officielle (`lineups=0`) et aucune disponibilité
  vérifiée par rencontre (`availability=0`) ; les 18 lignes
  `availability_events` ne couvrent pas les rencontres à venir.
- Les statistiques de match et les agrégats de saison sont séparés ; un
  agrégat ne remplace jamais une statistique de match dans le moteur.
- Les lignes de matchs non terminés ne sont pas utilisées.
- La fusion n'est pas revendiquée comme amélioration : le contrôle de double
  comptage montre qu'un XI identique à la référence donne `delta=0` et
  `fusion_active=0`.

Aucun nouvel appel API payant n'a été effectué.

---

## 6. Temps de réponse de l'Analyste IA

| Parcours | Temps | Résultat |
|---|---:|---|
| Rapport complet Chelsea–Liverpool | **6,9 s** | 200, 7 821 caractères, contexte unifié et XI présents |
| Chat LLM local `qwen3:14b` | 16,9–31,4 s | réponse générée puis **rejetée** |
| Fallback déterministe | **28,46 s** | analyse factuelle complète, aucun pari |
| Rapport d'un match terminé | 0,03 s | `pre_match_analysis=unavailable` |
| Match inconnu | 0,0 s | HTTP 404 |

Le délai du chat inclut l'appel LLM même lorsque la réponse est rejetée.
Le fallback est donc sûr mais pas instantané ; une optimisation consisterait
à router directement les demandes structurées vers le fallback.

---

## 7. Résultat de l'analyse IA

Le rapport `/api/analysis/report` est **VALIDÉ** : il produit et enregistre
un document complet, avec contexte collectif, contexte individuel, XI
probable, probabilités, marchés, limites et absence de cote réelle.

Le LLM local **échoue à la traçabilité** :

- date du match annoncée `2026-11-27` au lieu du coup d'envoi `2026-12-05` ;
- décomptes de forme faux (Chelsea 3/3/4 au lieu de 3/1/6 ; Liverpool
  4/3/3 au lieu de 6/2/2) ;
- blessures inventées (Caicedo, Lavia, Henderson, Isak, Gakpo, Szoboszlai,
  Wirtz, Barcola) ;
- joueurs absents du XI fourni (Van Dijk, Alisson) ;
- affirmations tactiques non fournies (possession, contre-attaques,
  corners, 4-3-3) ;
- réponse tronquée malgré `num_predict=900`.

Le garde de traçabilité rejette ces réponses. Le fallback déterministe est
**VALIDÉ** : il reprend les faits exacts, signale les données manquantes,
présente le XI comme probable et ne recommande aucun pari. L'analyste est
donc opérationnel en **mode sécurisé**, pas en mode LLM libre.

Robustesse testée :

| Cas | Résultat |
|---|---|
| Sans cotes | VALIDÉ — aucune value bet |
| Sans compositions | VALIDÉ — XI probable, lineups=0 affiché |
| Match terminé | VALIDÉ — analyse pré-match refusée |
| Match inconnu | VALIDÉ — 404 |
| Requête ambiguë (« Et lui ? ») | PARTIELLEMENT VALIDÉ — fallback honnête, pas de clarification |
| Match terminé avec kickoff futur | PARTIELLEMENT VALIDÉ — analyse refusée, incohérence de données ouverte |

---

## 8. Sources et reproductibilité

`source_policy_final.json` recense **12 sources**, 15 302 observations brutes
et 29 lignes de cache de cotes. Chaque source documente fournisseur,
catégorie, coût, quota, dernière collecte, fiabilité, champs et limites.

Statut **PARTIELLEMENT VALIDÉ** :

- les conditions d'utilisation d'ESPN, API-Football, KickoffAPI et StrikerAPI
  ne sont pas toutes revues et figées ;
- le budget StrikerAPI local reste incohérent (`known_remaining=484`,
  `monthly_cap=300`) ;
- les quotas API-Football/KickoffAPI sont repris du rapport précédent et
  n'ont pas été re-testés ;
- aucun nouveau fournisseur, aucune nouvelle clé, aucun appel.

Le brut existant est conservé quand le schéma le permet
(`player_match_stats.raw_json`, `raw_match_observations`). Les backtests
restent reproductibles avec `.tmp/backtest_strict_out/predictions.csv`
(2 354 rencontres, 2 904 candidates, 550 abstentions), la graine du bootstrap
et la règle de cutoff strictement antérieur au coup d'envoi.

---

## 9. Grille de scores et cohérence

L'implémentation utilise une borne **inclusive** :
`grid_size = (max_goals + 1)²`. Donc :

- une grille « 23×23 » signifiait 24 valeurs par équipe (0 à 23), soit
  **576 cellules** ;
- le libellé 23×23 était faux, pas le calcul.

Vérifications sur l'API `/api/predictions` :

| λ domicile / extérieur | Borne | Cellules | Somme 1X2 | Queue omise | Cotes équitables 1/N/2 |
|---|---:|---:|---:|---:|---|
| 0,4 / 1,9 | 15 | 256 | 0,9999999999999996 | 2,32e-10 | 14,476 / 5,202 / 1,354 |
| 1,623 / 1,602 | 14 | 225 | 1,0000000000000004 | 4,41e-10 | 2,578 / 4,288 / 2,639 |

La masse de grille et la queue omise somment à 1. Les cotes équitables sont
`1 / p`. L'EV n'est pas calculable sans cote de marché réelle. Les scores
affichés (`top_scores`) ne représentent que le top 5, pas la masse totale ;
la somme complète est dans `grid_mass`.

Le frontend affiche désormais « scores 0–N (M cellules) » et non « N × N ».
Le test navigateur existant ne vérifie pas ce libellé ; il vérifie les cartes
de décision et l'absence d'erreurs JavaScript.

---

## 10. Tests et contrôles

| Contrôle | Résultat |
|---|---|
| Suite complète `pytest` | **597 passed**, 1 warning, 7,13 s |
| Compilation Python (`compileall backend`) | **OK** |
| `PRAGMA integrity_check` | **ok** |
| `PRAGMA foreign_key_check` | **0 ligne** |
| `git diff --check` | **exit 0** |
| Test navigateur `betting-intelligence.browser.js` sur 8020 | **ok**, 8 cartes, 4 lignes « à éviter », aucune erreur JS |
| JSON des rapports | tous parsables |

Le test navigateur a été exécuté sur le serveur de test 8020 avec le code
courant. Il ne teste pas le laboratoire de grille ni le nouvel Analyste IA ;
ces parcours ont été vérifiés par API.

Deux régressions détectées pendant la passe ont été corrigées :

- le contexte multi-compétitions avait disparu du rapport à cause du
  filtrage par famille ; `load_all_historical_rows` sépare désormais le
  contexte descriptif de l'échantillon du modèle ;
- le prompt ne recevait plus le texte historique attendu par les tests ;
  il reçoit maintenant un texte borné et expurgé des dates.

Le fichier `backend/tests/test_recommendation_service.py` avait une ligne
vide finale signalée par `git diff --check` ; elle a été supprimée.

---

## 11. Problèmes restant ouverts

1. **LLM local non fiable** pour recopier des faits ; le fallback est sûr mais
   moins conversationnel. Ne pas présenter le modèle 14B comme validé.
2. **Fusion individuelle non démontrée** : aucune donnée joueur historique au
   cutoff ; le backtest reste `collective_only`.
3. **Pas de cotes réelles ni de paris pris** : ROI, CLV et value ne sont pas
   mesurables.
4. **Pas de compositions officielles, blessures ou suspensions vérifiées**
   pour les rencontres à venir.
5. **Traçabilité de fixture FPL partielle** : 3 883 lignes sans clé complète.
6. **Conditions d'utilisation non figées** pour plusieurs fournisseurs.
7. **Budget StrikerAPI incohérent** (`known_remaining` > `monthly_cap`).
8. **Incohérence temporelle de données** : des matchs notés terminés ont un
   coup d'envoi futur (ex. Elche–Atlético). Le rapport refuse l'analyse
   pré-match, mais la source doit être corrigée.
9. **Latence du chat** : 28 s car l'appel LLM est tenté avant le rejet. Une
   route directe vers le fallback pour les demandes structurées réduirait ce
   délai.
10. **Rapport historique** `final_quality_gate.json` conservé avec son libellé
    d'origine ; le champ `terminology_correction` et le document courant
    expliquent la correction.

---

## 12. Fichiers produits ou mis à jour

- `reports/matchiq_v4/model_class_distribution_audit.json`
- `reports/matchiq_v4/model_comparison_final.json`
- `reports/matchiq_v4/prediction_performance_final.json`
- `reports/matchiq_v4/player_coverage_current.json`
- `reports/matchiq_v4/prediction_profiling.json`
- `reports/matchiq_v4/ai_analyst_validation.json`
- `reports/matchiq_v4/source_policy_final.json`
- `docs/matchiq-v4/final-optimization-2026-11-29.md` (ce document)
- `docs/matchiq-v4/final-quality-gate.md` (libellé de grille corrigé)
- `backend/tests/test_analyst_traceability_guard.py` (nouveau)
- `backend/tests/test_input_fingerprint.py` (déjà ajouté, conservé)

## Conclusion

MatchIQ est désormais **plus rapide** (p95 2,05 s contre 92,04 s), **plus
cohérent** (grille et libellés), **plus sûr** (garde de traçabilité et
fallback factuel) et **mieux documenté** (7 rapports datés). Il n'est pas
prouvé plus précis que la référence Elo, la fusion individuelle n'est pas
démontrée, et l'Analyste IA reste partiellement validé : le rapport est
fiable, le LLM local ne l'est pas encore. Aucune de ces limites n'est
présentée comme une réussite.
