# Backtest mis à jour — MatchIQ 3.1

## Fenêtre et échantillon

| Indicateur | Valeur |
|---|---:|
| Fenêtre | 2025-11-29 → 2026-11-29 (365 jours) |
| Lignes historiques chargées | 31 802 |
| Lignes après déduplication | 31 647 |
| Candidats | 2 821 |
| Matchs évalués | **2 285** |
| Abstentions | **536** |
| — historique insuffisant | 493 |
| — identité non résolue | 23 |
| — autre historique insuffisant | 20 |
| Familles retenues (≥ 200 matchs) | 27 |

Le backtest est chronologique : les forces sont réestimées par famille et par mois, les profils joueurs sont figés au premier jour du mois, et aucun résultat postérieur au coup d'envoi n'est utilisé. Contrôles de fuite : `history_after_kickoff = 0`, `as_of_mismatch = 0`, `profile_bucket_after_kickoff = 0`.

## Comparaison sur exactement le même échantillon (n = 2 285)

| Modèle | Accuracy | Brier | Log Loss |
|---|---:|---:|---:|
| Ancien moteur (`legacy`) | 0,5033 | 0,6108 | 1,0205 |
| Collectif (`collective`) | **0,5177** | **0,5943** | **0,9958** |
| Fusionné (`fused`) | 0,5177 | 0,5943 | 0,9958 |
| Baseline naïve | 0,4398 | 0,6486 | 1,0724 |

Le modèle collectif améliore l'ancien moteur de **+1,44 point d'accuracy**, **−0,0165 de Brier** et **−0,0247 de Log Loss**. La fusion est identique au collectif à l'affichage agrégé : seuls **12 matchs** ont reçu un ajustement individuel, avec un décalage maximal de probabilité de **0,0145**.

## Intervalles de confiance à 95 % (bootstrap, 2 000 rééchantillonnages)

| Métrique | Valeur | IC 95 % |
|---|---:|---|
| Accuracy fusionnée | 0,5177 | **[0,4967 ; 0,5387]** |
| Brier fusionné | 0,5943 | **[0,5809 ; 0,6068]** |
| Log Loss fusionné | 0,9958 | **[0,9772 ; 1,0139]** |

L'intervalle d'accuracy inclut 0,50 : la supériorité sur le hasard n'est pas démontrée avec une confiance élevée sur ce seul échantillon.

## Par mode

| Mode | n | Accuracy collective | Brier collectif | Log Loss collectif |
|---|---:|---:|---:|---:|
| `individual_collective` | 25 | 0,5600 | 0,6037 | 1,0061 |
| `collective_only` | 2 260 | 0,5173 | 0,5941 | 0,9957 |

Le mode individuel ne concerne que **25 matchs** : toute conclusion sur sa supériorité serait prématurée. La fusion y est même légèrement moins bonne que le collectif seul (Brier 0,6046 vs 0,6037).

## Par compétition (échantillon principal)

| Famille | n | Accuracy | Brier | Log Loss |
|---|---:|---:|---:|---:|
| Italie Serie A | 291 | 0,5670 | 0,5709 | 0,9629 |
| Angleterre Premier League | 277 | 0,4549 | 0,6312 | 1,0465 |
| Espagne La Liga | 267 | 0,5243 | 0,5942 | 1,0007 |
| Allemagne Bundesliga | 220 | 0,5227 | 0,5812 | 0,9805 |
| Allemagne 3 Liga | 218 | 0,5000 | 0,6161 | 1,0244 |
| France Ligue 1 | 207 | 0,5362 | 0,5942 | 0,9926 |
| Portugal Primeira Liga | 205 | 0,5366 | 0,5569 | 0,9412 |
| Pays-Bas Eredivisie | 203 | 0,5172 | 0,5971 | 1,0001 |

La Premier League est la seule famille majeure sous 50 % d'accuracy sur cet échantillon ; ce n'est pas une preuve de faiblesse structurelle, mais un point à surveiller.

## Marchés secondaires

| Marché | n | Accuracy | Brier | Log Loss |
|---|---:|---:|---:|---:|
| `over_2_5` | 2 285 | 0,5716 | 0,2449 | 0,6824 |
| `btts_yes` | 2 285 | 0,5781 | 0,2443 | 0,6819 |

Ces marchés ne sont pas validés par la calibration et ne peuvent pas produire de recommandation.

## Calibration 3.1

**Échantillon :** 2 417 lignes ; **entraînement 1 450**, **évaluation 967**.

| Marché | Statut | Brier brut | Brier calibré | Log Loss brut | Log Loss calibré |
|---|---|---:|---:|---:|---:|
| `home_win` | **validé** | 0,224781 | 0,224781 | 0,641249 | 0,641249 |
| `away_win` | **validé** | 0,195292 | 0,195292 | 0,573863 | 0,573863 |
| `draw` | rejeté | 0,183444 | 0,183497 | 0,554732 | 0,554235 |
| `over_1_5` | rejeté | 0,161121 | 0,160540 | 0,502206 | 0,500477 |
| `over_2_5` | rejeté | 0,243746 | 0,242416 | 0,680418 | 0,677649 |
| `btts_yes` | rejeté | 0,243112 | 0,242895 | 0,679394 | 0,678849 |

Les méthodes `identity` pour `home_win`/`away_win` ne modifient pas les probabilités ; elles confirment seulement que le modèle est informatif par rapport à la baseline. Les quatre autres marchés restent rejetés.

## Journal

- 6 456 prédictions de backtest réglées par la calibration.
- 14 502 lignes de backtest dans `predictions`.
- 0 résultat manquant lors du règlement.
- 18 prédictions live non réglées (matchs futurs).

## Limites

- Aucune cote historique vérifiable : aucune rentabilité, ROI ou yield n'est calculé.
- La fusion n'est pas démontrée supérieure ; elle est équivalente au collectif sur 2 273 matchs et légèrement inférieure sur les 12 matchs ajustés.
- Le mode individuel ne couvre que 25 matchs.
- Le test final n'a pas été utilisé pour ajuster les coefficients ; la calibration utilise une séparation chronologique 1 450/967.
- 536 candidats restent non évalués, principalement par manque d'historique.
