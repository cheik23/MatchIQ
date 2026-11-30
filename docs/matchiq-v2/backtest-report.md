# MatchIQ 2.0 — Backtest reproductible

> **Mise à jour du 28/11/2026 — run de référence
> `reports/matchiq_v2_backtest_20261128_235047/`.** Trois modèles comparés sur
> **exactement 1 341 matchs** (1 429 candidats, 86 abstentions pour historique
> insuffisant, 2 identités non résolues) :
>
> | Modèle | Accuracy | Brier | Log loss |
> |---|---|---|---|
> | Ancien moteur | 50,34 % | 0,6167 | 1,0298 |
> | Nouveau collectif | **52,27 %** | **0,5933** | **0,9951** |
> | Nouveau fusionné | 52,27 % | 0,5933 | 0,9951 |
> | Naïve | 43,48 % | 0,6491 | 1,0730 |
>
> Sous-échantillons disjoints : `individual_collective` n=20 (ancien 45,0 % /
> 0,6136 ; collectif 60,0 % / 0,5862 ; fusion 60,0 % / 0,5891) et
> `collective_only` n=1 321 (collectif = fusion 52,16 %). **La fusion est
> mesurée, pas supérieure** : sur les 20 matchs où elle s'active elle dégrade
> légèrement le Brier. Contrôles de fuite : 0 / 0 / 0. Détail, couverture par
> compétition et saison, marchés, calibration et périodes dans
> `finalization-report.md` §4. Les chiffres du run 2026-11-28 16:00 ci-dessous
> sont conservés comme historique.
>
Script : `scripts/matchiq_v2_backtest.py`. Dernier run :
`reports/matchiq_v2_backtest_20261128_230658/` (`summary.json` + `predictions.csv`).
Le run `reports/matchiq_v2_backtest_20261128_160012/` est conservé : il ne
diffère que par le calcul de la courbe de calibration (bucket sur la probabilité
réellement maximale) ; les métriques globales, par compétition et par marché y
sont identiques à celles publiées ici.

Commande exacte :

```
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_backtest \
  --db backend/matchiq.sqlite3 --days 365 --limit 1600 \
  --families "england premier league,spain la liga,italy serie a,germany bundesliga,france ligue 1"
```

## 1. Réconciliation des deux chiffres contradictoires de l'audit

Les deux séries proviennent du **même script**
(`scripts/matchiq_history_audit_backtest.py`), de la **même fenêtre**
(2025-10-27 → 2026-10-27, 365 jours) et de la **même méthode**. Elles diffèrent
par l'état de la base au moment du run :

| Run | Résultats en base | Prédictions évaluées | Familles | Accuracy modèle | Accuracy référence |
|---|---|---|---|---|---|
| 2026-10-28 10:50 | 7 437 | 1 437 | 9 | **49,97 %** (49,90 % au run de 09:21) | **43,63 %** |
| 2026-10-29 19:46 | 28 229 | **2 687** | 20 | **50,20 %** | **44,29 %** |
| écart | +20 792 résultats importés | +1 250 | +11 | +0,23 pt | +0,66 pt |

Autrement dit : « 49,9 % contre 43,6 % » et « 50,20 % contre 44,29 % » ne sont
pas deux mesures du même échantillon, mais deux runs séparés par l'import de
20 000 résultats (openfootball/api_football), qui permet à 11 familles
supplémentaires de dépasser le seuil de 20 matchs antérieurs. Aucun des deux
chiffres n'était faux ; aucun n'était comparable à l'autre.

Le nombre « 2 687 » n'est donc **pas** une limite méthodologique du backtest :
c'est le nombre de matchs de la fenêtre appartenant à des familles éligibles à
cette date.

## 2. Protocole du nouveau backtest

1. **Aucune fuite** : pour chaque match candidat, `as_of = kickoff`, et seuls
   les résultats `kickoff < as_of` sont chargés. Les forces sont réestimées par
   famille et **par mois** (staleness ≤ 31 jours, borne déclarée 90).
2. **Fenêtre** : 2025-10-31 → 2026-10-31 (365 jours avant le dernier résultat).
3. **Familles** : seuil de 200 résultats historiques ; le run restreint aux cinq
   grands championnats (les 434 autres familles, dont 318 avec ≤ 5 matchs, sont
   listées dans `families_excluded_too_small`).
4. **Comparaisons** : fusion, collectif seul (mêmes forces, Δ = 0), référence
   naïve (fréquences de base 1/X/2 de la fenêtre).
5. **Métriques** : accuracy, Brier multiclasses, log loss, par compétition, par
   marché, calibration.

**Déduplication en mémoire.** Les 30 352 lignes de `historical_matches` sont
passées à `_dedupe_historical_rows` (aucune écriture en base) : la clé est
(famille, jour, équipe domicile, équipe extérieur **après résolution canonique
des noms**, score). Elle retire **132 lignes** (0,43 %) — la même rencontre
importée sous deux graphies d'équipe — et exclut **0** ligne pour scores
contradictoires (aucun groupe en conflit dans la base). Le backtest raisonne
donc sur **30 220 rencontres uniques**.

**Calibration.** Le bucket d'une prédiction est déterminé par sa **probabilité
maximale** (`p_max`), et la fréquence observée est celle de l'issue effectivement
choisie. Un premier run bucketait la probabilité d'une autre issue que celle
retenue : ses tranches étaient mécaniquement absurdes (419 prédictions
« 20–30 % » jamais gagnantes, 100 % de réussite observée sur les tranches
40–80 %). Le bug a été corrigé, et ce run est conservé sous
`reports/matchiq_v2_backtest_20261128_160012/` comme trace ; seules les tranches
du run `20261128_230658` sont publiées. Les métriques globales, par compétition
et par marché sont identiques dans les deux runs : le bug ne touchait que la
courbe.

Candidats : 1 429. Évalués : **1 341**. Abstentions : 86
(`insufficient_history`), 2 (`identity_unresolved`). Aucune exclusion après
coup d'œil aux résultats : les abstentions sont décidées avant la prédiction.

## 3. Résultats globaux (1 341 matchs)

| Modèle | Accuracy | Brier | Log loss |
|---|---|---|---|
| **Fusion / collectif (identiques)** | **52,20 %** | **0,5935** | **0,9953** |
| Référence naïve | 43,48 % | 0,6491 | 1,0730 |

- Gain d'accuracy : **+8,7 points** sur la référence naïve.
- Gain de Brier : **−0,0556** (soit −8,6 %).
- Gain de log loss : **−0,0777** (soit −7,2 %).

Sur les 1 437 prédictions du run historique de référence, l'ancien moteur
obtenait 49,97 % / Brier 0,6190 / log loss 1,0322. Le nouveau protocole, sur un
échantillon différent (1 341 matchs, 5 familles, forces réestimées par mois),
obtient 52,20 % / 0,5935 / 0,9953. **Ce n'est pas une comparaison contrôlée**
(échantillons et découpage différents) : elle indique une cohérence, pas une
supériorité prouvée. La comparaison contrôlée est celle du tableau §3
(même échantillon, même découpage, seule la référence change).

## 4. Résultats par compétition

| Compétition | n | Accuracy | Brier | Log loss | Réf. accuracy |
|---|---|---|---|---|---|
| Italy Serie A | 302 | **55,30 %** | 0,5818 | 0,9792 | 41,06 % |
| Spain La Liga | 274 | **54,38 %** | 0,5769 | 0,9734 | 50,00 % |
| Germany Bundesliga | 238 | 52,10 % | 0,5816 | 0,9806 | 43,28 % |
| France Ligue 1 | 229 | 51,09 % | 0,6037 | 1,0070 | 43,23 % |
| England Premier League | 298 | **47,99 %** | 0,6222 | 1,0347 | 40,27 % |

La Premier League est la plus difficile (47,99 %) et la seule sous 50 % : c'est
aussi la compétition la plus resserrée de l'échantillon. Ce résultat est
reporté tel quel, sans exclusion.

## 5. Résultats par marché

| Marché | n | Accuracy | Brier | Log loss |
|---|---|---|---|---|
| Over 2,5 buts | 1 341 | 55,78 % | 0,2485 | 0,6901 |
| BTTS oui | 1 341 | 55,48 % | 0,2484 | 0,6903 |

Les marchés de buts sont mieux calibrés que le 1N2 (Brier binaire ~0,248 vs
0,594 multiclasses) : la distribution de buts est plus stable que l'issue d'un
match, ce qui est cohérent avec la littérature.

## 6. Calibration

Courbe de calibration du choix 1N2 (probabilité maximale annoncée vs fréquence
réelle de réussite), produite à partir des 1 341 prédictions. Elle est
volontairement **brute** : aucune correction de calibration n'est appliquée au
modèle, la courbe sert à mesurer l'écart.

| Probabilité annoncée | n | Fréquence réelle | Écart |
|---|---|---|---|
| 30–40 % | 186 | 37,63 % | +2,6 pt (sous-confiance) |
| 40–50 % | 484 | 45,45 % | +0,5 pt |
| 50–60 % | 367 | 53,95 % | −1,1 pt (sur-confiance) |
| 60–70 % | 210 | 67,14 % | +2,1 pt (sous-confiance) |
| 70–80 % | 73 | 72,60 % | −2,4 pt (sur-confiance) |
| 80–90 % | 20 | 90,00 % | +5,0 pt (sous-confiance) |
| 90–100 % | 1 | 0,00 % | bucket inexploitable |

Écart calculé au milieu de la tranche (35 %, 45 %, …).

Lecture : le modèle est **globalement bien calibré** entre 30 % et 80 %, où se
trouvent 1 320 des 1 341 prédictions (98,4 %), avec des écarts inférieurs à
2,7 points et sans direction systématique — quatre tranches sont légèrement
sous-confiantes (l'issue annoncée se réalise un peu plus souvent que la
probabilité affichée) et deux légèrement sur-confiantes. Il n'y a donc pas de
biais exploitable du type « le modèle exagère toujours ses favoris », ni dans
l'autre sens.

Les tranches extrêmes ne portent aucune conclusion : la tranche 90–100 % ne
contient **qu'un seul match** (perdu) et la tranche 80–90 % vingt matchs. Elles
sont publiées par transparence, pas comme résultat.

Conséquence pratique : entre 45 % et 65 %, la probabilité affichée peut être
prise au pied de la lettre (±1,2 pt) ; en dessous de 40 % et au-dessus de 75 %,
elle ne vaut pas mieux qu'un ordre de grandeur, faute d'effectif.

## 7. Fusion vs collectif

**Fusion ≡ collectif sur 100 % des matchs évalués.** Ce n'est pas un
contournement : `zero_deltas` est vrai parce qu'aucune équipe ne dispose de 8
joueurs évaluables (contribution + probabilité de titularisation) sur ces
rencontres. Le script évite alors un recalcul inutile. Les tests synthétiques
(`test_fusion_is_active_and_direction_is_logical`,
`test_absence_reduces_expected_goals`) prouvent que la fusion s'active et
modifie les λ dès que les données existent. Voir `remaining-limitations.md`.

## 8. Journal

Le run a écrit **8 046 lignes** dans `predictions` (1 341 matchs × 6 marchés),
toutes `is_backtest = 1`. Elles ne sont jamais présentées comme des prédictions
publiées à l'époque ; elles servent à mesurer la stabilité et à alimenter les
métriques.

## 9. Ce que ce backtest ne prouve pas

- Aucun **ROI** : pas de cotes historiques dans la base.
- Aucune **comparaison au marché** sans marge.
- Aucune preuve que la fusion améliore les résultats : elle est inactive sur ces
  données.
- Le découpage entraînement/validation/test n'est pas segmenté en trois blocs
  disjoints : c'est un walk-forward continu, plus proche de l'usage réel, mais
  il ne fournit pas d'intervalle de confiance par bloc.
- Les 434 familles hors échantillon (dont 318 avec ≤ 5 matchs) ne sont pas
  évaluées.

## 10. Reproductibilité

- Aucune graine aléatoire n'intervient dans les métriques 1N2 (seule
  `probability_interval` est seedée, pour l'incertitude).
- L'ordre des lignes est stable (`ORDER BY kickoff`) et la déduplication est
déterministe (priorité de source : openfootball > football-data.org >
football-data.co.uk).
- Les forces sont réestimées de façon déterministe (maximum de vraisemblance).
- `summary.json` contient la fenêtre, les familles, les compteurs d'abstention
  et toutes les métriques ; `predictions.csv` contient une ligne par match
  (probabilités, λ, score, bonne réponse).
