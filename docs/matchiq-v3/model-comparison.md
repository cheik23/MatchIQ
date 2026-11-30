# Comparaison des modèles — MatchIQ 3.2

## Échantillon

- Fenêtre : 2025-11-29 → 2026-11-29 (365 jours).
- **2 354 matchs évalués** après l'import des 83 fixtures FPL (référence 3.1 : 2 285).
- Mêmes rencontres pour les trois modèles.
- 31 802 lignes chargées, 31 647 après déduplication dans l'export ; le backtest relit l'historique courant.
- Modèle : `matchiq-2.1.0`.

## Résultats globaux

| Modèle | n | Accuracy | Brier | Log-loss |
|---|---:|---:|---:|---:|
| Ancien (`legacy`) | 2 354 | 49,92 % | 0,6129 | 1,0233 |
| Collectif | 2 354 | **51,70 %** | **0,5953** | **0,9974** |
| Fusionné | 2 354 | 51,70 % | 0,5953 | 0,9974 |

Référence naïve sur le même échantillon : accuracy 43,84 %, Brier 0,6492, log-loss 1,0733.

Le collectif reste supérieur à l'ancien modèle de **+1,78 point** d'accuracy et **−0,0176** de Brier.

## Par mode

| Mode | n | Legacy acc / Brier | Collectif acc / Brier | Fusionné acc / Brier |
|---|---:|---|---|---|
| `individual_collective` | 48 | 43,75 % / 0,6425 | 56,25 % / 0,6064 | 56,25 % / 0,6069 |
| `collective_only` | 2 306 | 50,04 % / 0,6123 | 51,60 % / 0,5951 | 51,60 % / 0,5951 |

## Effet de la fusion

- **25** matchs avec ajustement individuel effectif.
- **2 329** matchs sans ajustement.
- Déplacement moyen absolu : **0,0178**.
- Déplacement maximal d'une probabilité : **0,0160**.

Le fusionné et le collectif sont identiques sur les 2 306 matchs `collective_only`. La différence ne peut venir que de 48 matchs individuels, dont 25 ajustés.

## Intervalle de confiance apparié

Comparaison **fusionné − collectif**, mêmes rencontres, bootstrap percentile à **2 000** rééchantillonnages (seed 20261129). Source : `reports/matchiq_v3_recovery/model_comparison.json`.

| Groupe | n | Δ Brier [IC 95 %] | Δ log-loss [IC 95 %] | Δ accuracy [IC 95 %] |
|---|---:|---|---|---|
| Tous | 2 354 | +0,000010 [−0,000035 ; +0,000054] | +0,000014 [−0,000047 ; +0,000072] | 0,000 [0,000 ; 0,000] |
| `individual_collective` | 48 | +0,000494 [−0,001674 ; +0,002548] | +0,000688 [−0,002252 ; +0,003516] | 0,000 [0,000 ; 0,000] |
| `collective_only` | 2 306 | 0,000 [0,000 ; 0,000] | 0,000 [0,000 ; 0,000] | 0,000 [0,000 ; 0,000] |
| Ajustement actif | 25 | +0,000948 [−0,003346 ; +0,005148] | +0,001321 [−0,004508 ; +0,006953] | 0,000 [0,000 ; 0,000] |
| Sans ajustement | 2 329 | 0,000 [0,000 ; 0,000] | 0,000 [0,000 ; 0,000] | 0,000 [0,000 ; 0,000] |

**Conclusion : aucune supériorité du fusionné n'est démontrée.** Les intervalles contiennent zéro ; l'accuracy est identique ; le sous-groupe ajusté ne compte que 25 matchs.

## Calibration

| Probabilité prédite | n | Réussite observée |
|---|---:|---:|
| 30–40 % | 346 | 36,42 % |
| 40–50 % | 893 | 46,02 % |
| 50–60 % | 603 | 53,07 % |
| 60–70 % | 314 | 65,29 % |
| 70–80 % | 133 | 75,94 % |
| 80–90 % | 57 | 84,21 % |
| 90–100 % | 8 | 75,00 % |

## Marchés

| Marché | n | Accuracy | Brier | Log-loss |
|---|---:|---:|---:|---:|
| Over 2,5 | 2 354 | 57,05 % | 0,2451 | 0,6829 |
| BTTS oui | 2 354 | 57,82 % | 0,2446 | 0,6826 |

Ces marchés restent **expérimentaux** : aucune stratégie n'est déclarée rentable sans historiques de cotes suffisants.

## Lecture

- Le collectif améliore l'ancien modèle sur l'échantillon complet.
- Le fusionné ne démontre aucun gain sur le collectif ; les 25 ajustements sont trop peu nombreux.
- L'ancien modèle legacy n'a pas d'intervalle propre dans cet export : la comparaison legacy est descriptive, pas inférentielle.
- Les résultats 3.2 (2 354 matchs) remplacent les chiffres 3.1 (2 285) ; ils ne doivent pas être mélangés.
