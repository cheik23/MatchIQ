# MatchIQ 2.0 — Intelligence collective

Module : `backend/app/v2/team_intelligence.py`. Données : `historical_matches`
(**30 556** résultats au 28/11/2026 : 30 352 d'origine + 204 consolidés) et
`fixtures`, jamais de valeur inventée.

## 1. Forces estimées

Deux modèles cohabitent, chacun avec un rôle précis.

### A. Modèle log-linéaire par compétition (niveau)

Sur une famille de compétition, pour chaque équipe :

```
buts attendus domicile = exp(base_dom + attaque_dom - défense_ext)
buts attendus extérieur = exp(base_ext + attaque_ext - défense_dom)
```

- `base_dom` / `base_ext` : moyennes de la compétition (prior).
- `attaque`, `défense` : écarts estimés par maximum de vraisemblance Poisson,
  avec **régularisation vers 0** et pondération temporelle (`_weight`) :
  un match d'il y a trois ans pèse moins qu'un match du mois dernier.
- Estimations **par famille et par mois** dans le backtest : `as_of` = début de
  mois, donc aucune information postérieure.

Chaque force expose `matches_used`, `goals_for/against`, `form_delta`,
`elo`, `reliability`. Une équipe sans historique suffisant est signalée
(`matches_used` faible) et le contexte s'abstient en dessous de 20 résultats.

### B. Elo (force relative, niveau des adversaires)

`fit_elo` met à jour un rating par différence de buts et avantage du terrain.
Il sert à qualifier la **qualité des adversaires** : cinq victoires contre des
équipes d'Elo 1 350 ne valent pas cinq victoires contre des équipes d'Elo 1 650.
L'Elo n'entre pas directement dans les λ (redondance avec le modèle de buts) ;
il est exposé dans le contexte et utilisé pour le diagnostic.

## 2. Forme collective

`form_stats` calcule, sur les 5, 10 derniers matchs et la saison, à domicile et
à l'extérieur :

- points par match, buts marqués/encaissés, différence de buts,
- séries (victoires consécutives), tendance (régression sur les 5 derniers).

`form_effect` transforme l'écart de forme en un **coefficient borné ±0,10**,
injecté dans les λ avec un poids `gamma_form = 0.5`. Le plafond est un choix
explicite : la forme récente ne doit pas dominer la force structurelle, et une
série de 3 matchs ne peut pas produire un λ irréaliste.

Avant 2.0, la forme était calculée mais **jamais appliquée**. Elle l'est
désormais, et un test vérifie la borne (`test_elo_orders_teams_and_form_effect_is_bounded`).

## 3. Chargement des résultats (robustesse)

`load_results(conn, competition_id, before)` :

1. source primaire `fixtures` (si ≥ 20 rencontres terminées avant `before`) ;
2. sinon repli sur `historical_matches`, avec résolution des libellés via le
   référentiel (`_team_core`, cache mémoire) et identifiants préfixés par la
   famille demandée.

Ce repli a été ajouté parce que le backfill `fixtures` s'est révélé partiel
(collisions de clé naturelle). Il garantit que 30 352 résultats restent
exploitables : `england premier league` renvoie 1 535 résultats, `france ligue 1`
1 306, au lieu de quelques lignes.

## 4. Contexte du match

Sont intégrés lorsqu'ils existent :

| Facteur | État |
|---|---|
| Avantage du terrain | oui (terme `base_dom`/`base_ext` + Elo) |
| Repos entre matchs | dérivable des dates, non utilisé dans les λ (effet non validé) |
| Fatigue / voyage | **non disponible** (pas de données de déplacement) |
| Enjeux sportifs | **non modélisé** (pas de classement daté fiable) |
| Absences | via la fusion (`availability_events`), si observées avant le match |
| Changement d'entraîneur | **non disponible** |
| Tactique / possession / pressing | **non disponible** (aucune source) |

Aucune de ces cases vides n'est comblée par une estimation : le contexte les
liste comme absentes (`notes`, `coverage`).

## 5. Ce que le module ne fait pas

- Il ne fusionne pas deux compétitions différentes (pas de force « européenne »
  transversale) : les bases de buts diffèrent trop (3. Liga vs Premier League).
- Il n'utilise pas les xG : seuls 243 lignes de stats joueurs en contiennent,
  aucune au niveau équipe.
- Il ne prédit pas de tactique ni de composition.

## 6. Vérifications

- `test_fit_league_recovers_stronger_attack` : une équipe qui marque 3 et
  encaisse 0 est classée devant une équipe qui marque 1 et encaisse 2.
- `test_elo_orders_teams_and_form_effect_is_bounded` : Elo ordonné, forme bornée.
- `test_load_results_never_uses_future_matches` : 25 rencontres insérées,
  9 retournées avant le 10 janvier — aucune fuite.
- Backtest : `collective_only` est le mode réel de 100 % des matchs évalués
  (aucune donnée joueur exploitable sur ces rencontres).
