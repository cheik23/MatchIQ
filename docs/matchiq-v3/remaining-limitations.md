# MatchIQ 3.0 — limites restantes

Date : 2026-11-29. Chaque limite est mesurée ou vérifiée dans le code ; aucune
n'est une hypothèse.

## 1. Données actuelles

### 1.1 Résultats périmés

Dernier résultat : **2026-11-01**. Au 29/11, l'historique a **27 jours de
retard**. Le job `results` ne fait qu'une consolidation locale : il ne peut pas
créer les scores absents de `matches`.

**Conséquence** : pas de règlement live, pas de backtest 3.0 représentatif de la
saison en cours.

### 1.2 Fixtures passées sans score

**2 873** rencontres de `matches` sont passées sans score, dont 41 Serie A,
36 Ligue des champions, 36 Ligue Europa, 71 Championship, 58 League One.

**Conséquence** : le calendrier donne l'illusion d'une couverture alors que les
résultats manquent.

### 1.3 Horizon futur trop court

**153** matchs futurs, tous avant le **30/11/2026**, dont 144 aujourd'hui.

**Conséquence** : aucune analyse ne peut être préparée pour décembre.

### 1.4 Cotes absentes ou périmées

- `matchiq_manual_odds` : **0** ligne.
- `matchiq_odds_cache` : **9** instantanés, **7** exploitables.
- Dernière capture : **2026-10-29 14:22 UTC**, soit ~30,6 jours.
- Cotes sur un match futur : **0**.

**Conséquence** : aucune valeur espérée vérifiable ; tous les verdicts 3.0
sortent en `no_odds`. Ce n'est pas un choix de conception, c'est un manque de
données.

### 1.5 Compositions et absences

`lineups = 0`, `availability_events = 0`. Les chemins de code existent et sont
testés sur données synthétiques, mais aucune donnée réelle n'est disponible.

**Conséquence** : capacité 6 bloquée ; aucun XI confirmé ; aucun ajustement de
composition réel.

### 1.6 Classements officiels

`matchiq_sportapi_standings = 0`. Les classements affichés par
`v3/competition_state.py` sont **calculés** depuis `historical_matches`.

**Conséquence** : ne jamais les présenter comme officiels.

## 2. Données historiques et individuelles

### 2.1 Couverture individuelle

- 2 770 profils, **782** avec statistiques, **461** avec minutes > 0.
- 8 020 lignes, **1 402 (17,5 %)** liées par identité exacte et **1 611 (20,1 %)** par date + équipe.
- 60 rencontres distinctes, **21** retrouvées dans l'historique.
- Compétitions couvertes : Premier League (7 910 lignes), Championship (40),
  League Two (70).

**Conséquence** : la fusion ne peut être évaluée que sur 20 matchs ; les autres
championnats restent en `collective_only`.

### 2.2 xG limité à la Premier League

Le xG/xA existe : **7 910 lignes**, **674 joueurs**, 342,96 xG et 207,68 xA
cumulés, sous les champs `expected_goals` / `expected_assists`. Il n'existe
cependant que pour le flux FPL (Premier League, plus quelques lignes
Championship/League Two).

**Conséquence** : aucune intelligence de finition fiable hors Premier League ;
les classements des autres compétitions restent des classements de production
observée. Le proxy buts + passes n'est utilisé que lorsque le xG manque.

### 2.3 Identité et doublons

- 55 groupes d'identité en doublon, 55 lignes excédentaires, **5** groupes avec
  scores divergents.
- 12 conflits de match.
- 29 entités en file de résolution.

**Conséquence** : une même rencontre peut être comptée deux fois dans un
classement ou un backtest non dédupliqué.

### 2.4 Profondeur inégale

Saisons 2015/16 et 2016/17 absentes ; 2021/22 ne contient que 612 rencontres.
La moyenne de buts (2,78) et les taux 1N2 globaux masquent ces différences.

**Conséquence** : toute comparaison doit être stratifiée par saison et par
compétition.

### 2.5 Compétitions européennes

Champions League : 36 résultats. Europa League et Conference League : **0**
résultat historique, alors que 36 fixtures non renseignées existent pour chacune
dans `matches`.

**Conséquence** : pas d'analyse européenne fiable.

## 3. Modèles et décision

### 3.1 Fusion non prouvée

Sur 20 matchs `individual_collective` : Brier 0,5891 (fusion) vs 0,5862
(collectif seul), log loss 0,9856 vs 0,9820. La fusion est active, mesurée,
mais **pas supérieure**.

**Conséquence** : ne pas la présenter comme une amélioration.

### 3.2 Calibration limitée

6 modèles enregistrés, **2 validés** (`home_win`, `away_win`), 4 rejetés
(`draw`, `over_1_5`, `over_2_5`, `btts_yes`). Validation sur backtest
uniquement (1 341 échantillons par marché), pas sur live.

**Conséquence** : `value_candidate` n'est possible que sur deux marchés, et
seulement avec une cote réelle fraîche.

### 3.3 Journal live vide

18 prédictions live (3 matchs), **0 réglée**. Aucune mesure de performance
réelle.

### 3.4 Backtest 2.0 non rejoué

Le dernier backtest (1 341 matchs, 52,27 % collectif, Brier 0,5933) date du
28/11/2026 et n'a pas été rejoué après la réparation des identifiants ni après
une actualisation des résultats. Les 0 fuite annoncés restent une affirmation
du rapport 2.0, non re-mesurée en P0.

## 4. Interface et automatisation

### 4.1 Interface 3.0 absente

La page « Intelligence unifiée » affiche les probabilités 2.0, pas les verdicts
3.0 (`value`, `watch`, `no_bet`, `no_odds`, `avoid`), ni la fraîcheur, ni
l'absence de cote.

### 4.2 Aucun ordonnanceur

Les 3 jobs sont explicites (CLI/POST). Aucun cron ni worker embarqué. Aucune
alerte automatique de retard.

### 4.3 Aucun test frontend

La suite teste l'API et les moteurs, pas le rendu ni les interactions.

## 5. Gouvernance

- Aucun déploiement, aucune base distante, aucune dépense.
- Aucune mise automatique : la validation de chaque mise reste manuelle.
- Aucune donnée supprimée : les doublons et conflits sont conservés.
- Toute affirmation chiffrée doit citer `reports/matchiq_v3_p0/inventory.json`
  ou une sortie de test.

## 6. Documents du prompt maître non encore produits

Produits en P0 :

- `executive-diagnostic.md`
- `keep-improve-remove-add.md`
- `provider-coverage.md`
- `historical-data-quality.md`
- `current-data-freshness.md`
- `automation-and-refresh.md`
- `regression-tests.md`
- `remaining-limitations.md`

Restent à produire, quand les phases correspondantes auront des résultats
réels : `competition-intelligence.md`, `team-performance-ranking.md`,
`player-performance-ranking.md`, `match-context-analysis.md`,
`unified-intelligence-validation.md`, `odds-intelligence.md`,
`bet-decision-engine.md`, `backtest-results.md`, `live-prediction-results.md`.

Ces documents ne doivent pas être créés vides ni remplis de chiffres
provisoires présentés comme définitifs.
