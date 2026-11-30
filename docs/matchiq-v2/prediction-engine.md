# MatchIQ 2.0 — Moteur prédictif

Fichiers : `backend/app/prediction_engine.py` (façade et modèle collectif),
`backend/app/v2/goals_model.py` (distribution et marchés),
`backend/app/v2/unified_context.py` (λ fusionnés).

> **Mise à jour du 28/11/2026.** La façade expose désormais le mode réellement
> utilisé (`individual_collective`, `collective_only` ou `insufficient_data`) et
> les libellés de marché côté serveur. Une prévision peut s'abstenir : quand
> l'historique est insuffisant, la réponse porte `insufficient_data` au lieu
> d'une probabilité fabriquée. Backtest de référence : 1 341 matchs,
> ancien 50,34 % / collectif 52,27 % (Brier 0,5933) — voir
> `finalization-report.md` §4.

## 1. Modèle retenu

Poisson bivarié avec correction **Dixon-Coles** (τ sur les scores 0-0, 1-0,
0-1, 1-1), ρ estimé par maximum de vraisemblance borné à ±0,20 sur une grille de
0,01, **uniquement si au moins 200 résultats** sont disponibles (`estimate_rho`
retourne 0 sinon). Aucun modèle plus complexe n'a été retenu : la validation
montre que le gain ne serait pas démontrable avec la couverture actuelle.

λ issus du contexte unifié :

```
λ_dom = exp(base_dom + att_dom − def_ext + 0.5·forme_dom + 0.8·Δatt_dom − 0.7·Δdef_ext)
λ_ext = exp(base_ext + att_ext − def_dom + 0.5·forme_ext + 0.8·Δatt_ext − 0.7·Δdef_dom)
```

avec bornes `[0.05 ; 4.5]` pour éviter qu'une force aberrante ne produise un λ
irréaliste, et `Δdef = 0` (voir `unified-intelligence-engine.md` §8).

## 2. Corrections apportées

| Défaut | Correction | Preuve |
|---|---|---|
| prior défensif domicile appliqué à la mauvaise moyenne | `home_defence` remplacé par la moyenne encaissée **à l'extérieur** par l'adversaire (`away_mean`) | comparaison avant/après dans `reconstruction-report.md` |
| moyenne défensive extérieure mal appariée | même correction symétrique | idem |
| forme calculée mais non utilisée | `_form_effect` borné ±0,10, poids 0,5 dans les λ | `test_elo_orders_teams_and_form_effect_is_bounded` |
| repli silencieux sur échantillon faible | `InsufficientHistoryError` conservée ; contexte `abstain` < 20 résultats | `test_unresolved_identity_abstains`, backtest `skipped` |
| marchés étiquetés par le libellé | `v2.goals_model` produit clé + seuil + libellé ensemble | `test_over_thresholds_are_ordered_and_labelled` |
| `context=` absent | paramètre optionnel, rétro-compatible (défaut : collectif) | suite existante : 471 tests verts |

## 3. Marchés pris en charge

| Famille | Marchés |
|---|---|
| Résultat | 1, X, 2, double chance 1N/12/N2 |
| Buts | Over/Under 0,5 · 1,5 · 2,5 · 3,5 · 4,5 |
| Les deux marquent | BTTS oui/non |
| Propreté | clean sheet domicile/extérieur, victoire sans encaisser |
| Écart | victoire par 1, 2, 3+ buts (domicile et extérieur) |
| Par équipe | plus/moins de 0,5 à 4,5 buts par équipe |
| Scores exacts | grille complète exposée, **non recommandée** comme pari |

Chaque marché a **une seule** source de vérité : `MARKET_LABELS` +
`market_probabilities`. Le frontend ne peut plus inventer un seuil : si la clé
n'en porte pas, le marché est refusé (`frontend/matchiq-best-choices.js`,
`classify`).

## 4. Cohérence mathématique

- Grille normalisée à 1 après correction τ.
- 1N2 : somme = 1 à 1e-9.
- `over_0_5 > over_1_5 > over_2_5 > over_3_5` par construction.
- Double chance 1N = P(1) + P(X) (et non une approximation).
- Le backtest renormalise si une somme s'écarte de plus de 1e-4 et compte ces
  cas (`inconsistent_1x2`) au lieu de les masquer.

## 5. Incertitude

- `coverage` : nombre de résultats, de joueurs évaluables, compositions,
  disponibilités, cotes, identité.
- `mode` : `full` / `collective_only` / `abstain` — visible dans l'API et le
  journal.
- `probability_interval` : Monte Carlo seedé (300 tirages) sur λ ± σ, renvoie
  p5–p95 pour 1N2, over 2,5 et BTTS. Utilisé pour les badges d'incertitude.
- `reliability` des forces et des profils : un match à faible historique est
  marqué, pas masqué.

## 6. Probabilité vs valeur

Le moteur distingue explicitement :

| Notion | Où |
|---|---|
| Probabilité estimée | `market_probabilities` |
| Cote proposée | `odds` (saisie/import) |
| Probabilité implicite | 1/cote |
| Marge bookmaker | somme des implicites − 1 |
| Probabilité de marché hors marge | implicite normalisée |
| Valeur espérée | `p·cote − 1`, seulement si cote réelle |

Règle appliquée : aucune recommandation n'est produite sans cote réelle. Le
classement des « meilleurs choix » écarte les marchés saturés (> 85 %) : une
probabilité de 90 % n'est pas une valeur, c'est une évidence bon marché.

## 7. Reproductibilité

- `MODEL_VERSION = "matchiq-2.0.0"` dans le moteur, `"goals-dc-v2.0"` dans la
  distribution, `"fusion-v2.0"` dans le contexte.
- `inputs_hash` (SHA-256 tronqué) sur les entrées du contexte.
- Backtest : `as_of` explicite par match, forces réestimées par famille et par
  mois, aucune donnée postérieure (`kickoff_utc < as_of`).

## 8. Ce que le moteur refuse de faire

- Prédire sans historique suffisant (abstention).
- Prédire un match commencé (HTTP 409).
- Attribuer une probabilité à un marché inconnu (`selection_settles` → `None`).
- Produire une « valeur » sans cote.
- Utiliser une composition ou une blessure non observée avant le coup d'envoi.
