# MatchIQ 3.0 — Moteur de décision

Module : `backend/app/v3/decision.py`. Entrées : un match non commencé, les
probabilités du moteur 2.0, les cotes réellement stockées. Sortie : une décision
par marché et un verdict de rencontre, chacun avec ses raisons.

## 1. Cotes : lecture et marge

| Source | Table | Fraîcheur acceptée |
|---|---|---|
| Saisie manuelle (Winamax ou autre) | `matchiq_manual_odds` | 72 h |
| Cache API-Football | `matchiq_odds_cache` (`status='ok'`) | 6 h |

Les deux ne fournissent que le 1N2. Une cote incomplète (moins de trois issues)
ou périmée donne `status = incomplete` ou `stale` et **interdit** toute décision
de valeur. La marge est retirée proportionnellement :

```
p_implicite_i = 1 / cote_i
overround     = Σ p_implicite_i          (ex. 1,06 → marge 6 %)
p_juste_i     = p_implicite_i / overround
```

## 2. Décision par marché

| Condition | Décision | Raison |
|---|---|---|
| mode `insufficient_data` | `avoid` | `donnees_insuffisantes` |
| probabilité < 3 % | `avoid` | `probabilite_trop_faible` |
| aucune cote | `no_odds` | `cote_absente` |
| EV ≤ +3 % | `no_value` | `esperance_insuffisante` |
| EV > +3 %, marché non validé | `value_unconfirmed` | `calibration_non_validee` |
| EV > +3 %, marché validé | `value_candidate` | `esperance_positive` + `modele_calibre_hors_echantillon` |

```
EV      = p_modele × cote − 1
edge    = p_modele − p_juste
Kelly   = (p_modele × cote − 1) / (cote − 1), plafonné à 5 % de bankroll
```

Le plafond de Kelly est une mesure de sécurité, pas une optimisation de
rendement : aucune mise n'est recommandée sans passage par la couche humaine.

## 3. Verdict de rencontre

| Verdict | Signification |
|---|---|
| `value` | au moins un marché validé avec EV > +3 % |
| `watch` | écart positif mais marché non validé : **ne pas parier** |
| `no_bet` | cotes présentes, aucune espérance suffisante |
| `no_odds` | aucune cote : rien à évaluer (ce n'est pas un mauvais match) |
| `avoid` | données insuffisantes ou aucun marché exploitable |

Les marchés sont triés : valeur, non confirmé, sans valeur, écarté, sans cote.
Chaque réponse porte `limits`, qui énumère ce que la décision ne prouve pas.

## 4. Vérifications réelles (28/11/2026)

```
GET /api/v3/decision/espn-eng.1-401879229   (Everton – Liverpool, 29/11)
→ verdict : no_odds   ["cotes_missing", "aucune_cote_pour_aucun_marche"]
→ 48 marchés évalués, 0 avec cote réelle
→ marchés validés disponibles : away_win, home_win
```

Aucune cote future n'existe en base : 9 instantanés 1N2 seulement, tous
antérieurs au 29/10/2026. Le moteur refuse donc de conclure, ce qui est le
comportement attendu.

## 5. Ce que le module ne fait pas

- Il ne collecte pas de cotes : il lit ce qui est déjà stocké (aucune dépense,
  aucun scraping).
- Il ne convertit pas les marchés autres que le 1N2 : une cote Over/Under ou
  BTTS n'existe pas encore en base, donc ces marchés restent `no_odds`.
- Il ne parie pas : il produit `stake_suggested_percent` uniquement pour un
  `value_candidate`, et la décision reste soumise à revue.
