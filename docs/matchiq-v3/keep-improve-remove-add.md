# MatchIQ 3.0 — audit KEEP / IMPROVE / REPLACE / DISABLE / REMOVE / ADD

Date : 2026-11-29. Chaque décision est fondée sur un fichier existant et, quand
elle est chiffrable, sur `reports/matchiq_v3_p0/inventory.json`.

Aucune fonction n'est supprimée dans cette phase. Les décisions `DISABLE`
concernent uniquement l'affichage ou l'usage, jamais l'effacement des données.

## 1. Synthèse

| Décision | Nombre | Portée |
|---|---:|---|
| KEEP | 6 | imports historiques, forces, moteur de probabilités, journal, fusion (expérimentale), simulation manuelle |
| IMPROVE | 10 | actualisation, identité, stats joueurs, profils, backtest, calibration, décision, état des compétitions, cotes legacy, interface |
| DISABLE | 2 | classements officiels sans source, compositions/absences présentées comme confirmées |
| ADD | 1 | marchés secondaires (handicap asiatique, corners, cartons) après validation dédiée |
| REPLACE | 0 | aucun remplacement sans preuve supérieure |
| REMOVE | 0 | aucune suppression de donnée ou de fonction |

## 2. Décisions détaillées

| Fonction | Fichier | Preuve mesurée | Impact sportif | Impact prédictions | Coût technique | Risque de régression | Décision |
|---|---|---|---|---|---|---|---|
| Import historique multi-sources | `backend/app/openfootball_provider.py`, `openligadb_provider.py`, `football_data_org_provider.py`, `espn_provider.py` | 30 556 résultats, 2014-07-19 → 2026-11-01, 9 sources | couverture large, profondeur inégale | socle du backtest | faible | faible | **KEEP** |
| Consolidation locale des résultats | `backend/app/v2/refresh.py` (`job_results`) | 204 lignes ajoutées, 204 ids NULL réparés, idempotent | rend exploitables les scores déjà collectés | évite un backtest sur données incomplètes | faible | faible (testé) | **IMPROVE** : ajouter l'actualisation réseau, pas seulement la copie locale |
| Identité des équipes et alias | `backend/app/match_identity.py`, `backend/app/v2/team_registry.py`, table `team_aliases` | 12 163 alias, 4 175 équipes canoniques, 55 doublons, 29 entités en file | évite de confondre deux clubs homonymes | sans identité fiable, aucune force n'est comparable | moyen | moyen | **IMPROVE** : traiter les 5 groupes à scores divergents et les 11 équipes manquantes |
| Statistiques joueurs FPL | `scripts/matchiq_v2_player_import.py` | 7 910 lignes, 674 joueurs, xG 342,96 / xA 207,68, 2 508 titularisations, 224 134 minutes | couvre la Premier League uniquement | fusion possible sur 20 matchs seulement | moyen (674 requêtes, cache) | faible | **IMPROVE** : étendre la couverture à d'autres compétitions, pas le xG (déjà présent) |
| Profils joueurs | `backend/app/v2/player_intelligence.py` | 461 profils, 922 lignes `player-v2.1`, xG/xA lus depuis `expected_*`, proxy buts + passes en repli | note par poste et régularité | contribution individuelle | moyen | moyen | **IMPROVE** : n'utiliser le proxy que pour les sources sans xG et l'indiquer dans l'API |
| Forces des équipes | `backend/app/v2/team_intelligence.py` | utilisé par le moteur unifié ; forces offensives/défensives, Elo, forme | lecture correcte des rapports de force | base des λ | faible | faible | **KEEP** |
| Fusion joueurs / équipes | `backend/app/v2/unified_context.py` | 20 matchs `individual_collective`, Brier 0,5891 vs 0,5862 collectif | prise en compte du XI | **pas de supériorité démontrée** | moyen | moyen | **KEEP**, étiqueté expérimental ; ne pas la présenter comme meilleure |
| Moteur de probabilités | `backend/app/prediction_engine.py`, `backend/app/v2/goals_model.py` | Dixon-Coles + Poisson, 6 marchés | scénarios de buts | 1 341 matchs de backtest | moyen | moyen | **KEEP** |
| Backtest | `scripts/matchiq_v2_backtest.py` | 8 046 prédictions réglées, 1 341 matchs évalués | compare les modèles | mesure la qualité | moyen | faible | **IMPROVE** : rejouer après actualisation des résultats, stratifier par saison et par marché |
| Journal live | `backend/app/v2/journal.py` | 18 prédictions live, 0 réglée, garde de coup d'envoi | suivi réel | mesure honnête | faible | faible | **KEEP** ; le règlement attend les résultats |
| Calibration | `backend/app/v3/learning.py` | 6 modèles, 2 validés (`home_win`, `away_win`), 4 rejetés | aucune | gate de valeur | moyen | faible | **IMPROVE** : plus d'échantillons, validation par saison, calibration live |
| Décision et cotes | `backend/app/v3/decision.py` | 9 instantanés, 7 exploitables, 0 cote future ; verdicts `no_odds` | sélection/refus | EV et Kelly plafonné | moyen | faible | **IMPROVE** : saisie manuelle Winamax exposée, cotes horodatées, marché par marché |
| État des compétitions | `backend/app/v3/competition_state.py` | 449 familles, 27 retenues à ≥ 50 résultats ; classement calculé | lecture de la saison | contexte | moyen | faible | **IMPROVE** : libellés anglais/français dupliqués, classement non officiel |
| Cotes API legacy | `backend/app/api_football_odds_provider.py`, `backend/app/recommendation_service.py` | 9 lignes `matchiq_odds_cache`, 0 cote future | prix du marché | EV legacy 1N2 | moyen | moyen | **IMPROVE** : une seule voie de décision, la couche 3.0 ; ne pas maintenir deux calculs d'EV |
| Simulation de paris | `backend/app/betting_simulation.py` | 0 pari, 0 sélection, table de cotes manuelles | aucune | aucune | faible | faible | **KEEP**, usage manuel uniquement ; aucune mise automatique |
| Analyste IA | `backend/app/analyst.py` | explications textuelles | lisibilité | **ne doit produire aucun chiffre** | faible | moyen | **IMPROVE** : séparer explication et calcul, refuser toute probabilité inventée |
| Interface « Intelligence unifiée » | `frontend/matchiq-unified.js`, `frontend/index.html` | page 2.0, aucun verdict 3.0 | lecture | affichage des probabilités | moyen | faible | **IMPROVE** : ajouter verdict, fraîcheur, absence de cote, mode |
| Classements officiels SportAPI | `backend/app/sportapi_standings.py`, table `matchiq_sportapi_standings` | 0 ligne | classement officiel | contexte | faible | faible | **DISABLE** tant qu'aucune donnée n'est stockée ; ne pas afficher un classement « officiel » calculé |
| Compositions et absences | `lineups`, `availability_events`, `backend/app/v2/unified_context.py` | 0 ligne chacune | XI réel | ajustement du XI | moyen | moyen | **DISABLE** pour tout affichage « confirmé » ; conserver les chemins de code testés |
| Marchés secondaires | absent | aucune cote AH/corners/cartons | marchés populaires | inconnu | élevé | élevé | **ADD** seulement après validation dédiée et cotes réelles ; pas de probabilité expérimentale présentée comme fiable |

## 3. Mauvaises pratiques examinées

| Pratique | État constaté | Décision |
|---|---|---|
| Classement par probabilité brute | la couche 3.0 trie par décision puis par marché, pas par probabilité | **KEEP** la règle ; ne pas réintroduire de tri par probabilité dans l'UI |
| Notes de joueurs non documentées | `player-v2.1` documente percentile, fiabilité et proxy de repli | **KEEP** avec mention de la fiabilité |
| Analyses tactiques non documentées | aucune source tactique dans la base | **DISABLE** toute affirmation tactique |
| Pondérations manuelles non calibrées | les seuils 3 % / +3 % / Kelly 5 % sont des garde-fous, pas des coefficients de modèle | **KEEP** comme garde-fous, documentés |
| Repli silencieux vers les moyennes | les modes `collective_only` et `insufficient_data` sont explicites | **KEEP** |
| Confrontations directes surpondérées | aucune variable H2H dans le moteur 3.0 | **KEEP** l'absence |
| Recommandations malgré données manquantes | `value_unconfirmed` et `no_odds` bloquent | **KEEP** |
| Indicateurs de confiance non validés | fiabilité et ECE existent ; pas de « % de confiance » global | **KEEP** la prudence |
| Prédictions expérimentales présentées comme fiables | fusion non prouvée, marchés rejetés | **IMPROVE** l'étiquetage dans l'UI |
| Calculs financiers sur cotes non horodatées | `collect_odds` exige une fraîcheur (6 h cache / 72 h manuel) | **KEEP** |

## 4. Ce qui n'est pas décidé dans cette phase

- Le remplacement du moteur de probabilités : aucune comparaison n'a été
  exécutée en P0, donc aucun `REPLACE` n'est justifié.
- La suppression des doublons : elle exige une règle de réconciliation et une
  sauvegarde ; elle n'est pas autorisée par la mission.
- L'ajout des marchés asiatiques : il dépend de cotes réelles, aujourd'hui
  inexistantes.
