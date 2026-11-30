# Validation du moteur de décision — MatchIQ 3.1

## Marchés calibrés

| Marché | Statut | Brier brut | Brier calibré | Log Loss brut | Log Loss calibré |
|---|---|---:|---:|---:|---:|
| `home_win` | **validé** (identité) | 0,224781 | 0,224781 | 0,641249 | 0,641249 |
| `away_win` | **validé** (identité) | 0,195292 | 0,195292 | 0,573863 | 0,573863 |
| `draw` | rejeté | 0,183444 | 0,183497 | 0,554732 | 0,554235 |
| `btts_yes` | rejeté | 0,243112 | 0,242895 | 0,679394 | 0,678849 |
| `over_1_5` | rejeté | 0,161121 | 0,160540 | 0,502206 | 0,500477 |
| `over_2_5` | rejeté | 0,243746 | 0,242416 | 0,680418 | 0,677649 |

Les quatre marchés rejetés ne sont jamais promus en recommandation : ils peuvent produire `value_unconfirmed` (watch), jamais `value_candidate`.

## Décisions du 29 novembre 2026

### Çorum FK – Kocaelispor

- Cotes : **absentes**.
- Mode : `insufficient_data`.
- Verdict : **`avoid`** (données insuffisantes).
- Les six marchés sont `avoid` avec la raison `donnees_insuffisantes` ; aucune cote n'a été inventée.
- La décision `no_odds` n'est pas utilisée ici car l'abstention pour données insuffisantes est prioritaire. La rencontre n'est pas transformée en `no_bet`.

### Udinese – Fiorentina

- Cotes fraîches : 3,25 / 3,81 / 2,30.
- Verdict : **`watch`**.
- `draw` : `value_unconfirmed` (p = 0,2725, cote 3,81, EV = +0,0382) mais calibration rejetée.
- `away_win` et `home_win` : `no_value`.
- `btts_yes`, `over_1_5`, `over_2_5` : `no_odds` (marchés non collectés).

### Everton – Liverpool

- Cotes fraîches : 4,69 / 4,36 / 1,80.
- Verdict : **`value`**.
- `home_win` : `value_candidate` (p = 0,261043, cote 4,69, EV = +0,2243), marché calibré.
- `draw` : `value_unconfirmed` (p = 0,260874, cote 4,36, EV = +0,1374), calibration rejetée.
- `away_win` : `no_value`.
- `btts_yes`, `over_1_5`, `over_2_5` : `no_odds`.

## Contrôles

- La cote utilisée est une cote réelle, capturée à 05:45 UTC.
- La fraîcheur est contrôlée (seuil existant `CACHE_MAX_AGE_HOURS`).
- La marge est retirée par `devig` avant comparaison.
- Les probabilités 1N2 sont cohérentes (somme proche de 1).
- Les marchés sans cote restent `no_odds` ; aucun `no_bet` n'est forcé.
- Aucune recommandation n'a été ajoutée pour remplir un quota.

## Limites

- Une seule rencontre a un `value_candidate` ; ce n'est pas une preuve de rentabilité.
- Les cotes proviennent de bookmakers différents selon l'issue ; la meilleure cote par issue peut être difficile à obtenir en pratique.
- Les marchés over/BTTS ne sont pas encore collectés, donc le moteur ne peut pas les valoriser.
- Le mode `insufficient_data` de Çorum empêche toute décision de valeur, même si des cotes étaient ajoutées.
