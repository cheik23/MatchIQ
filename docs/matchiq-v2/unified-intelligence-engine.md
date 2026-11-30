# MatchIQ 2.0 — Moteur d'intelligence unifiée (fusion)

Module : `backend/app/v2/unified_context.py`. C'est le cœur du chantier :
un seul contexte par match, produit par les deux intelligences.

> **Mise à jour du 28/11/2026 (version `fusion-v2.1`).** La fusion est
> opérationnelle et vérifiée sur données réelles :
>
> - **XI de référence** = 11 plus grosses minutes de la saison ; **XI probable**
>   = 11 plus grosses minutes attendues (minutes récentes × p(titulaire) ×
>   disponibilité). Les changements sont listés avec leur contribution.
> - `Δ = (capacité probable − capacité référence) / capacité référence`, borné
>   à ±0,35 puis **multiplié par la fiabilité** de l'échantillon. **XI identique
>   ⇒ Δ = 0 exactement**, fusion `active: false`, motif
>   `xi_identical_to_reference`. Aucune pénalité arbitraire d'absence.
> - Trois modes renvoyés par l'API : `individual_collective` (≥ 11 joueurs
>   évaluables par équipe, fiabilité ≥ 0,20, ≥ 20 résultats), `collective_only`,
>   `insufficient_data`.
> - Exemple réel Everton–Liverpool : 2 changements, Δ −0,0150 / −0,0055,
>   λ 1,10–1,57. Le backtest active la fusion sur 9 des 1 341 matchs, avec un
>   décalage maximal de probabilité de 2,35 pt — apport mesuré, non supérieur.
>
> Détail : `finalization-report.md` §3 et §4.
>
## 1. Principe : niveau + écart

```
niveau  = forces collectives (résultats de l'équipe)
écart   = capacité de l'XI probable − capacité de l'XI de référence
λ       = exp(base + attaque − défense_adverse + forme + γ·écart)
```

- Les buts d'un attaquant sont **déjà** dans les buts collectifs de son équipe :
  les additionner créerait un double comptage. La fusion n'ajoute donc qu'un
  **écart relatif à la composition habituelle**.
- Si la composition attendue est la composition de référence,
  `écart = 0` **exactement** : le modèle se réduit au modèle collectif.
  Propriété vérifiée par `test_capacity_is_zero_delta_on_reference_lineup` et
  `test_fusion_is_active_and_direction_is_logical`.

`γ_attack = 0.8`, `γ_defence = 0.7` (dans `goals_model.expected_goals`),
écart borné à ±0,35 (`DELTA_CAP`) puis multiplié par la fiabilité moyenne des
profils : une fusion peu fiable pèse peu.

## 2. Capacité d'un effectif

`_capacity(profiles)` retourne `(current, reference, used, reliability)` :

```
current   = Σ (probabilité de titularisation × disponibilité × contribution)
reference = Σ contribution des 11 joueurs les plus utilisés de la saison
```

Propriétés :

- même échelle pour les deux termes (somme de contributions en buts/90) ;
- `reference` représente l'équipe « type », pas l'équipe la plus chère ;
- `used` compte seulement les joueurs avec contribution **et** probabilité de
  titularisation connues ;
- `reliability` = moyenne des fiabilités individuelles.

## 3. Effet des joueurs sur l'équipe (P2.2)

Cas couverts et testés :

| Situation | Comportement |
|---|---|
| Composition habituelle | Δ = 0, prédiction strictement collective |
| Attaquant titulaire `out` | `current` baisse → Δ < 0 → λ domicile diminue |
| Remplaçant de même valeur | Δ revient à 0 (comparaison relative) |
| Joueur `doubtful` | poids 0,5 (pas 0, pas 1) |
| Moins de 8 joueurs évaluables | Δ = 0 + note « effectif incomplet », mode `collective_only` |
| Composition inconnue | `start_probability = None` → joueur ignoré, pas inventé |
| Équipe sans historique | mode `abstain` si `results < 20` |

Aucune soustraction de « note du joueur absent » au score global : le moteur
recalcule la capacité de l'XI probable, ce qui intègre le remplaçant réel.

## 4. Effet de l'équipe sur les joueurs (P2.3)

Chaque profil est construit avec `competition` et `team_name`, et la
contribution est calculée sur les minutes réellement jouées dans ce contexte.
Le contexte expose `players.home/away` avec contribution, fiabilité,
disponibilité : l'interface peut expliquer **pourquoi** un joueur pèse.

Limite assumée : sans données de coéquipiers à grande échelle, on ne mesure pas
la « qualité du collectif » comme multiplicateur individuel ; on évite ainsi
d'attribuer au joueur le mérite du collectif (ou l'inverse).

## 5. Associations et complémentarité (P2.4)

Non implémenté, et documenté comme tel (`fusion.synergy = "not_measured"`).
Raison : 353 lignes de stats joueurs sur 78 matchs ne permettent aucune
estimation robuste d'association (co-occurrence, combinaisons de passe). Créer
un score de complémentarité serait une invention.

## 6. Double comptage (P2.5)

Trois niveaux distincts, jamais additionnés :

1. **Contribution individuelle** : buts/90 d'un joueur (fenêtre, fiabilité).
2. **Performance collective observée** : buts de l'équipe (modèle de forces).
3. **Effet de composition** : écart de capacité XI probable vs référence.

Les dépendances sont traitées par construction : le point 1 ne sert qu'à
calculer un écart *relatif* (point 3), jamais un niveau absolu. Un test vérifie
que Δ = 0 quand rien ne change, ce qui interdit le double comptage silencieux.

## 7. Contexte produit

`MatchContext.as_dict()` contient :

- `mode` : `full` | `collective_only` | `abstain` ;
- forces domicile/extérieur (`attack`, `defence`, `elo`, `form_delta`,
  `matches_used`, `reliability`) ;
- `baseline` (priors de compétition) et `fusion` (4 deltas, statut défensif,
  synergie) ;
- `rho` (Dixon-Coles), `expected_goals` ;
- `coverage` : résultats, joueurs, compositions, disponibilités, cotes,
  identité ;
- `players` : profils détaillés ;
- `notes` : explications lisibles (« effectif incomplet », « données
  individuelles insuffisantes ») ;
- `inputs_hash` : SHA-256 tronqué des entrées, pour prouver la reproductibilité ;
- `abstain_reason` : `identity_unresolved` | `insufficient_history`.

Persistance : `match_analysis_context` (une ligne par match et par `as_of`).

## 8. Défense : pourquoi ΔD = 0

La contribution défensive en buts exigerait un coefficient κ reliant tacles/
interceptions/duels à des buts évités. Avec 353 lignes et aucune vérité
terrain défensive fiable, κ n'est pas identifiable. Le champ est donc exposé
`unavailable` et `delta_defence_* = 0`. L'alternative (κ arbitraire) aurait
fabriqué un effet.

## 9. Vérifications

| Test | Ce qui est prouvé |
|---|---|
| `test_capacity_is_zero_delta_on_reference_lineup` | Δ = 0 à composition habituelle |
| `test_capacity_drops_when_star_is_unavailable` | absence → capacité moindre |
| `test_fusion_is_active_and_direction_is_logical` | mode `full`, Δ = 0, λ > 0 |
| `test_absence_reduces_expected_goals` | absence connue avant match → λ baisse |
| `test_absence_known_after_kickoff_is_ignored` | anti-fuite |
| `test_missing_player_data_degrades_to_collective_only` | repli honnête |
| `test_unresolved_identity_abstains` | abstention sur identité |

## 10. État sur données réelles

Sur les 30 352 résultats, **aucun** match évalué par le backtest ne dispose de
8 joueurs évaluables par équipe : la fusion est donc inerte (`fusion ≡
collectif`). Ce n'est pas un bug de câblage — les tests synthétiques prouvent
qu'elle s'active dès que les données existent — mais un manque de matière
première. Voir `remaining-limitations.md`.
