# MatchIQ 3.0 — qualité des données historiques

Date : 2026-11-29. Mesures issues de `scripts/matchiq_v3_inventory.py`
(`reports/matchiq_v3_p0/inventory.json`). Aucune valeur estimée.

## 1. Volume et profondeur

| Indicateur | Valeur |
|---|---:|
| Résultats historiques | 30 556 |
| Première rencontre | 2014-07-19 |
| Dernière rencontre | 2026-11-01 |
| Saisons distinctes | 10 |
| Familles de compétitions | 449 |
| Libellés de compétitions | 500 |
| Équipes canoniques (famille + nom) | 4 175 |
| Buts moyens par rencontre | 2,78 |
| Victoires domicile | 44,14 % |
| Nuls | 25,28 % |
| Victoires extérieur | 30,58 % |

La profondeur est **inégale** : les saisons 2015/16 et 2016/17 sont absentes,
2021/22 ne contient que 612 rencontres, tandis que 2024/25 en contient 8 474.
Un backtest global mélange donc des périodes très différemment couvertes.

## 2. Répartition par saison

| Saison | Résultats |
|---|---:|
| 2014/15 | 180 |
| 2018/19 | 2 011 |
| 2019/20 | 1 272 |
| 2020/21 | 2 325 |
| 2021/22 | 612 |
| 2022/23 | 2 886 |
| 2023/24 | 6 209 |
| 2024/25 | 8 474 |
| 2025/26 | 4 345 |
| 2026/27 | 2 242 |

## 3. Provenance

| Source | Résultats | Commentaire |
|---|---:|---|
| openfootball | 15 886 | jeu public CC0 |
| openfootball-europe | 10 366 | même famille de données |
| openligadb | 1 972 | données ouvertes allemandes |
| api_football | 1 714 | tier existant |
| football-data.org | 224 | tier existant |
| football-data.co.uk | 190 | fichiers publics |
| consolidated:espn | 173 | consolidation locale |
| consolidated:api_football | 19 | consolidation locale |
| consolidated:openligadb | 12 | consolidation locale |

Chaque ligne conserve `data_source`. En revanche, l'historique ne stocke pas de
couple `event_time` / `observed_at` : la date du fait sportif est connue, la date
à laquelle MatchIQ l'a obtenu ne l'est pas pour les imports historiques. C'est
une limite de traçabilité à corriger en P1.

## 4. Intégrité

| Contrôle | Résultat |
|---|---:|
| Identifiants NULL (avant réparation) | 204 |
| Identifiants NULL (après réparation) | **0** |
| Doublons d'identifiant | 0 |
| `PRAGMA integrity_check` | `ok` |
| Groupes d'identité en doublon | 55 |
| Lignes excédentaires | 55 |
| Groupes à scores divergents | 5 |
| Conflits de match | 12 |
| Rencontres futures dans l'historique | 0 |
| Équipes identiques domicile/extérieur | 0 |
| Scores négatifs | 0 |
| Compétitions vides | 0 |

### 4.1 Réparation des identifiants

Le 29/11/2026, 204 lignes consolidées par le refresh 2.0 avaient `id = NULL`.
La clé primaire TEXT de SQLite accepte NULL si `NOT NULL` n'est pas déclaré.

- identifiant déterministe : `consolidated:<sha1(compétition|jour|domicile|extérieur)>` ;
- 204 lignes reprises, 0 restante ;
- aucun score, aucune équipe, aucune provenance modifié ;
- test : `test_legacy_null_ids_are_repaired_without_duplication`.

### 4.2 Doublons

Les 55 groupes ne sont **pas** supprimés. Cinq groupes présentent des scores
différents : ils sont conservés comme conflits, conformément à la règle « ne
jamais écraser une observation par une autre ». Une déduplication en masse
exigerait une règle de réconciliation et une sauvegarde dédiée.

## 5. Couverture des compétitions

| Compétition | Résultats | Saison 2026/27 | Statut |
|---|---:|---:|---|
| Premier League | 1 554 | 34 | couverte |
| Championship | 48 | 48 | insuffisante |
| Ligue 1 | 1 479 | 30 | couverte |
| Ligue 2 | 426 | 4 | couverte, saison partielle |
| La Liga | 1 544 | 34 | couverte |
| Segunda División | 592 | 8 | couverte, saison partielle |
| Serie A | 1 552 | 42 | couverte |
| Serie B | 709 | 13 | couverte |
| Bundesliga | 1 253 | 29 | couverte |
| 2. Bundesliga | 1 024 | 7 | couverte |
| Eredivisie | 2 400 | 27 | couverte |
| Primeira Liga | 2 462 | 14 | couverte |
| Premiership (Écosse) | 1 104 | 10 | couverte |
| Champions League | 36 | 36 | insuffisante |
| Europa League | 0 | 0 | absente |
| Conference League | 0 | 0 | absente |

## 6. Statistiques individuelles

| Indicateur | Valeur |
|---|---:|
| Profils joueurs | 2 770 |
| Joueurs avec statistiques | 782 |
| · FPL | 674 |
| · KickoffAPI | 108 |
| Lignes de statistiques | 8 020 |
| · FPL | 7 910 |
| · KickoffAPI | 110 |
| Joueurs avec minutes > 0 | 461 |
| Minutes cumulées | 224 134 |
| Titularisations | 2 508 |
| Buts | 305 |
| Passes décisives | 286 |
| Arrêts | 668 |
| Tacles | 3 641 |
| Récupérations | 10 922 |
| Cartons jaunes | 453 |
| Cartons rouges | 22 |
| Lignes xG (`expected_goals`) | 7 910 |
| Lignes xA (`expected_assists`) | 7 910 |
| Joueurs avec xG | 674 |
| xG cumulé 2026/27 | 342,96 |
| xA cumulé 2026/27 | 207,68 |
| Profils persistés (`player_ratings`) | 461 joueurs / 922 lignes |
| Compositions | 0 |
| Absences | 0 |

### 6.1 Liaison aux rencontres

| Mesure | Valeur |
|---|---:|
| Lignes portant une `fixture_key` | 4 027 |
| Rencontres distinctes | 60 |
| Rencontres retrouvées dans l'historique | 21 |
| **Lignes liées par identité exacte** | **1 402 / 8 020 (17,5 %)** |
| Lignes liées par date + équipe | 1 611 / 8 020 (20,1 %) |
| Joueurs liés (identité exacte / date + équipe) | 669 / 714 |

Le rapport 2.0 annonçait 4 027 lignes « rattachées » ; c'était le nombre de
lignes portant une clé. Deux mesures indépendantes donnent 1 402 (identité
exacte) et 1 611 (date + équipe). Les autres portent majoritairement sur des
rencontres de novembre 2026 absentes de l'historique.

### 6.2 xG et xA

Les champs ne s'appellent pas `xg` / `xa` mais `expected_goals`,
`expected_assists`, `expected_goal_involvements` et
`expected_goals_conceded`, avec des valeurs texte. Chaque ligne FPL les
contient :

| Indicateur | Lignes | Joueurs | Cumul |
|---|---:|---:|---:|
| xG | 7 910 | 674 | 342,96 |
| xA | 7 910 | 674 | 207,68 |
| xG + xA | 7 910 | 674 | 550,60 |
| xGA | 7 910 | 674 | 3 717,88 |

Le rapport 2.0 « 674 joueurs avec xG » est donc **confirmé**. Le proxy
buts + passes de `player_intelligence.py` ne sert que pour les sources qui
n'exposent pas ces champs (KickoffAPI).

## 7. Compositions, absences, cotes

| Donnée | Volume | Conséquence |
|---|---:|---|
| Compositions (`lineups`) | 0 | aucun XI confirmé, aucun ajustement réel de composition |
| Absences (`availability_events`) | 0 | aucune blessure/suspension datée |
| Cotes manuelles | 0 | aucune saisie Winamax |
| Instantanés de cotes | 9 (7 exploitables) | tous du 27–29/10/2026 |
| Cotes sur match futur | 0 | aucune valeur espérée calculable |
| Classements officiels | 0 | seuls des classements calculés existent |

## 8. Ce que l'historique permet réellement

**Permis :**

- backtest 1N2 et marchés de buts sur les compétitions couvertes ;
- comparaison de modèles sur échantillons identiques ;
- profils joueurs sur la Premier League 2026/27 ;
- fusion sur les 20 rencontres où les deux XI sont évaluables.

**Non permis :**

- conclure sur la valeur d'un pari sans cote ;
- évaluer une composition ou une absence ;
- comparer les équipes de deux championnats sans ajustement de niveau ;
- utiliser le xG sur les compétitions hors Premier League (il n'existe que pour FPL) ;
- traiter les 55 doublons comme des observations indépendantes ;
- régler le journal live tant que 2 873 fixtures passées n'ont pas de score.

## 9. Reproductibilité

```bash
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_inventory
```
