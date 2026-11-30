# Blocages restants — MatchIQ 3.1

## Données encore manquantes

| Blocage | Volume mesuré | Impact |
|---|---:|---|
| Fixtures passées sans résultat | **1 901** (1 673 sans résultat trouvé, 181 doublons, 47 résultats historiques non rattachés) | pas de score, pas de règlement |
| Fixtures en doublon | **181** | ne pas agréger avant arbitrage |
| Résultats dans l'historique sans fixture | **47** | non rattachés à `matches` |
| Résultats ambigus non appliqués | **27** | paires ESPN/OpenFootball |
| Conflits de score isolés | **5 groupes** | aucune vérité officielle |
| Entrées d'identité ouvertes | **15** | libellés d'équipes non prouvés |
| Statistiques joueurs non résolues | **5 997 / 8 020 (74,78 %)** | moteur individuel partiel |
| Compositions | **0** | pas de onzes |
| Absences/disponibilités | **0** | pas de contexte |
| Cotes futures collectées | **5 rencontres** | couverture partielle |
| Matchs sans cote dans le cache | **2 `no_odds`** | pas de décision de valeur |
| Marchés de calibration rejetés | **4** (`draw`, `btts_yes`, `over_1_5`, `over_2_5`) | pas de recommandation validée |

## Blocages de couverture fournisseur

- **API-Football gratuit** : résultats limités au 28 novembre ; les 22–27 novembre sont refusés.
- **OpenFootball** : pas de novembre 2026.
- **Cotes** : disponibles sur certaines rencontres seulement, 1N2 uniquement ; pas de reconstruction historique.
- **Classements** : seuls PL, SA, PD, BL1, FL1 sont stockés.
- **Calendrier** : horizon 30 jours maximum dans le pipeline existant, pas 60.

## Incohérence officielle / base

Les classements officiels ne peuvent pas être reproduits par la base locale, qui ne contient qu'une partie des matchs 2026/27. Exemple Arsenal : 11 matchs / 28 points officiels contre 6 matchs / 13 points en base. Aucun classement de force interne n'a donc été calculé.

## Ce qui n'a pas été fait

- Aucune suppression de doublon historique.
- Aucune fusion des 5 conflits de score.
- Aucune composition ni disponibilité inventée.
- Aucune cote historique inventée.
- Aucun déploiement, commit ou migration distante.
- Aucune mise financière.
- Aucun ordonnanceur système installé.

## Conditions de fin

| Condition | État |
|---|---|
| 2 873 fixtures avec statut documenté | **fait** (2 940 lignes, dont les 2 873 initiales) |
| Résultats officiels disponibles réconciliés | **fait pour 974** ; 1 673 sans résultat gratuit |
| Résultats contradictoires isolés | **fait** (5 groupes + 30 conflits ouverts) |
| Identités ambiguës explicites | **fait** (50 doublons, 5 conflits, 15 entrées ouvertes) |
| Calendrier futur actualisé | **fait** (1 142 fixtures jusqu'au 28/12) |
| Classements cohérents | **partiel** : officiels stockés, base incomplète |
| Liaison joueurs démontrée | **fait** (1 402 confirmées + 621 probables) |
| 18 prédictions vérifiées | **fait** (3 futures, 0 réglée) |
| Cotes futures collectées | **fait partiellement** (5 rencontres, 135 snapshots) |
| Journal des observations | **fait** (14 852 observations, dont 12 824 `refresh`) |
| Tests de non-régression | **fait** (511 passed) |
| Intégrité de la base | **fait** (`ok`, clés étrangères propres) |

## Décision recommandée

La base est utilisable pour l'analyse collective et le suivi des rencontres futures, mais **pas** pour une recommandation individuelle complète ni pour un classement de force officiel. Les 5 conflits de score et les 181 doublons doivent rester exclus des agrégations jusqu'à arbitrage humain.
