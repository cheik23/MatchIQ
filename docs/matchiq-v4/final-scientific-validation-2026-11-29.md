# MatchIQ 4.0 — Finalisation scientifique, intelligence individuelle et Analyste IA

**Date :** 29 novembre 2026  
**Dépôt :** `~/MatchIQ`, branche `main`, HEAD `6f4b1f02d0106081a670fbece5a4a5ccf9e00974`  
**Périmètre :** comparaison collectif/Elo, calibration du nul, profils joueurs, fusion, Analyste IA, décisions, interface, tests.  
**Guardrails :** aucun commit, push, déploiement, appel API payant, achat, pari réel ou suppression de données.

La base principale contient **31 885** rencontres historiques. La sauvegarde
antérieure aux optimisations est `.tmp/matchiq.before-final-optimization.sqlite3`
(**507 232 256 octets**). Aucune ancienne prédiction n'a été réécrite et aucun
paramètre du modèle n'a été ajusté sur les résultats du test final.

Les rapports antérieurs sont conservés. Ce document remplace, pour les chiffres
de cette passe, les valeurs de `final-optimization-2026-11-29.md` lorsque les
deux diffèrent : le bootstrap a été réexécuté avec la graine `20261129` et les
rapports JSON courants font foi.

---

## 0. Réponses directes

| Question | Réponse | Statut |
|---|---|---|
| 1. Le collectif est-il préférable à Elo ? | Meilleur Brier et log-loss en estimation ponctuelle, moins bon en accuracy et macro-F1 ; **aucune supériorité statistique démontrée**. | **PARTIELLEMENT VALIDÉ** |
| 2. Les probabilités de nul sont-elles calibrées ? | Moyenne proche et ECE faible, mais distribution trop étroite et nul presque jamais argmax. Aucune calibration déployée faute de gain hors échantillon. | **PARTIELLEMENT VALIDÉ** |
| 3. L'analyse individuelle enrichit-elle les prochaines rencontres ? | Oui pour le contexte descriptif de 35 rencontres sur 80 ; **aucun gain prédictif démontrable**. | **PARTIELLEMENT VALIDÉ** |
| 4. La fusion apporte-t-elle une information indépendante et utile ? | Non démontré. Les signaux partagent de l'information et aucun résultat futur ne permet de mesurer un gain. | **BLOQUÉ PAR LES DONNÉES** |
| 5. Le LLM produit-il une analyse factuellement fiable ? | Non : 1 appel sur 4 passe les contrôles ; les 3 autres sont rejetés. Le LLM reste expérimental et non décisionnel. | **PARTIELLEMENT VALIDÉ** |
| 6. Le fallback déterministe est-il assez rapide ? | Le fallback seul prend **0,042–0,085 s**. Les 28,46 s observées auparavant étaient l'attente du LLM **puis** le repli, pas le repli seul. | **PARTIELLEMENT VALIDÉ** |
| 7. Les décisions restent-elles protégées ? | Oui : 9 gardes sur 9, 47 tests ciblés, aucun marché `value_eligible`. | **VALIDÉ** |

---

## 1. Modèle collectif face à Elo

Source commune : `.tmp/backtest_strict_out/predictions.csv`, **2 354**
rencontres identiques pour tous les modèles, du **29 novembre 2025** au
**29 novembre 2026**. Classes réelles : **1 032** domicile, **594** nul,
**728** extérieur. Elo est construit chronologiquement, sans snapshot manquant
(`missing_snapshots=0`).

### 1.1 Métriques globales

| Modèle | Accuracy | Brier | Log-loss | Macro-F1 | Balanced accuracy |
|---|---:|---:|---:|---:|---:|
| Historique | 49,915 % | 0,612919 | 1,023283 | 0,366811 | 0,425754 |
| Collectif | 51,6992 % | **0,595299** | **0,997437** | 0,381658 | 0,443532 |
| Elo | **52,0816 %** | 0,599745 | 1,004298 | **0,383869** | **0,446035** |

Le collectif améliore le Brier de **0,004446** et le log-loss de **0,006861**
face à Elo. Il perd **0,3823 point** d'accuracy, **0,002211** de macro-F1 et
**0,002502** de balanced accuracy. Ces écarts sont des estimations ponctuelles :
la section suivante teste leur incertitude.

### 1.2 Bootstrap apparié par rencontre

**3 000 tirages**, graine `20261129`, unité de rééchantillonnage = rencontre.
Les modèles ne sont pas supposés indépendants : chaque tirage réutilise la même
rencontre pour les deux modèles.

Convention : `delta = collectif − référence`, calculé sur les 2 354 rencontres
complètes. Les IC et les probabilités viennent du bootstrap ; le rapport
conserve aussi `bootstrap_mean_delta`, légèrement différent du delta ponctuel.
Pour l'accuracy, le macro-F1 et la balanced accuracy, une valeur positive
favorise le collectif. Pour le Brier et le log-loss, une valeur négative
favorise le collectif. Un IC contenant zéro interdit de déclarer une
supériorité ; `significant` teste l'exclusion de zéro des deux côtés. Les
deltas d'accuracy, de macro-F1 et de balanced accuracy sont des proportions :
`0,017842` correspond à **+1,7842 point** de pourcentage.

#### Collectif contre historique

| Métrique | Delta | IC95 | Probabilité que le collectif soit meilleur | Significatif |
|---|---:|---:|---:|---|
| Accuracy | +0,017842 | [+0,002549 ; +0,032710] | 98,97 % | **Oui** |
| Brier | −0,017621 | [−0,024396 ; −0,011163] | 100,00 % | **Oui** |
| Log-loss | −0,025846 | [−0,035485 ; −0,016566] | 100,00 % | **Oui** |
| Macro-F1 | +0,014847 | [+0,001935 ; +0,027889] | 98,60 % | **Oui** |
| Balanced accuracy | +0,017779 | [+0,003520 ; +0,031701] | 99,23 % | **Oui** |

Le moteur collectif bat significativement l'historique sur les cinq métriques.

#### Collectif contre Elo

| Métrique | Delta | IC95 | Probabilité que le collectif soit meilleur | Significatif | Favori ponctuel |
|---|---:|---:|---:|---|---|
| Accuracy | −0,003823 | [−0,014868 ; +0,006797] | 22,40 % | **Non** | Elo |
| Brier | −0,004446 | [−0,008768 ; +0,000066] | 97,33 % | **Non** | Collectif |
| Log-loss | −0,006861 | [−0,013544 ; +0,000124] | 97,17 % | **Non** | Collectif |
| Macro-F1 | −0,002211 | [−0,011453 ; +0,006654] | 31,27 % | **Non** | Elo |
| Balanced accuracy | −0,002502 | [−0,012774 ; +0,007368] | 30,60 % | **Non** | Elo |

**Conclusion :** le Brier et le log-loss sont meilleurs en points, mais leurs
IC incluent zéro. L'accuracy, le macro-F1 et la balanced accuracy sont
légèrement favorables à Elo, sans signification statistique. Aucune supériorité
du collectif sur Elo n'est démontrée. Aucune fusion n'est justifiée par ces
données.

### 1.3 Stabilité par saison

| Saison | n | Nuls réels | Nuls argmax collectif | Acc. collectif | Brier collectif | Log-loss collectif | Acc. Elo | Brier Elo | Log-loss Elo |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2025/26 | 1 928 | 25,571 % | 1 | 51,712 % | 0,592476 | 0,993221 | 52,490 % | 0,596284 | 0,998567 |
| 2026/27 | 426 | 23,709 % | 0 | 51,643 % | 0,608072 | 1,016517 | 50,235 % | 0,615411 | 1,030231 |

Le collectif est meilleur en Brier et log-loss sur les deux saisons, mais
l'accuracy est inférieure à Elo en 2025/26 et supérieure en 2026/27. La
stabilité n'est donc pas uniforme.

### 1.4 Stabilité par compétition

Seules les compétitions avec **au moins 100 rencontres** sont présentées. Le
rapport contient les autres groupes ; les groupes de 43 et 74 rencontres, ainsi
que les groupes de quelques matchs, ne permettent aucune conclusion ferme.

**Collectif**

| Compétition | n | Nuls réels | Nuls argmax | Accuracy | Brier | Log-loss | Macro-F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Brésil Serie A | 116 | 24,138 % | 0 | 48,276 % | 0,609098 | 1,015504 | 0,329168 |
| Angleterre Premier League | 346 | 29,191 % | 0 | 46,243 % | 0,630895 | 1,047235 | 0,353274 |
| France Ligue 1 | 207 | 24,638 % | 0 | 53,623 % | 0,594159 | 0,992640 | 0,397076 |
| Allemagne 3. Liga | 218 | 24,312 % | 0 | 50,000 % | 0,616145 | 1,024398 | 0,359032 |
| Allemagne Bundesliga | 220 | 25,000 % | 0 | 52,273 % | 0,581245 | 0,980536 | 0,387768 |
| Italie Serie A | 291 | 20,619 % | 0 | **56,701 %** | **0,570921** | **0,962914** | **0,420861** |
| Italie Serie B | 128 | 30,469 % | 1 | 45,312 % | 0,618580 | 1,027455 | 0,321195 |
| Pays-Bas Eredivisie | 203 | 27,586 % | 0 | 51,724 % | 0,597085 | 1,000129 | 0,385773 |
| Portugal Primeira Liga | 205 | 26,341 % | 0 | 53,658 % | 0,556907 | 0,941243 | 0,405839 |
| Espagne La Liga | 267 | 21,723 % | 0 | 52,434 % | 0,594208 | 1,000714 | 0,364649 |

**Elo**

| Compétition | n | Accuracy | Brier | Log-loss | Macro-F1 |
|---|---:|---:|---:|---:|---:|
| Brésil Serie A | 116 | 51,724 % | 0,614246 | 1,025071 | 0,350877 |
| Angleterre Premier League | 346 | 43,931 % | 0,628797 | 1,041039 | 0,330726 |
| France Ligue 1 | 207 | 52,657 % | 0,596195 | 0,997946 | 0,391623 |
| Allemagne 3. Liga | 218 | 52,294 % | 0,608917 | 1,015131 | 0,378875 |
| Allemagne Bundesliga | 220 | 53,636 % | 0,592550 | 0,994777 | 0,396668 |
| Italie Serie A | 291 | 54,983 % | 0,584309 | 0,980378 | 0,407589 |
| Italie Serie B | 128 | 52,344 % | 0,626938 | 1,042170 | 0,390091 |
| Pays-Bas Eredivisie | 203 | 53,202 % | 0,590579 | 0,991442 | 0,399703 |
| Portugal Primeira Liga | 205 | 55,122 % | 0,562371 | 0,947276 | 0,417432 |
| Espagne La Liga | 267 | 51,311 % | 0,606595 | 1,025847 | 0,357927 |

Le collectif gagne l'accuracy dans 4 compétitions sur 10 (Premier League,
Ligue 1, Serie A, La Liga) et le Brier dans 7 sur 10. Ces gains globaux
masquent des dégradations locales.

### 1.5 Stabilité par camp favori, écart Elo et disponibilité

| Groupe | n | Acc. collectif | Brier collectif | Acc. Elo | Brier Elo |
|---|---:|---:|---:|---:|---:|
| Favori collectif = domicile | 1 594 | 52,886 % | 0,585176 | 53,388 % | 0,590214 |
| Favori collectif = extérieur | 760 | 49,211 % | 0,616529 | 49,342 % | 0,619736 |
| Écart Elo Q1 (≤ 47,9) | 589 | 42,615 % | 0,647469 | 43,973 % | 0,650193 |
| Écart Elo Q2 (≤ 102,0) | 588 | 43,707 % | 0,649601 | 43,367 % | 0,653232 |
| Écart Elo Q3 (≤ 182,4) | 588 | 52,891 % | **0,608004** | 53,231 % | **0,604788** |
| Écart Elo Q4 (> 182,4) | 589 | 67,572 % | 0,476234 | 67,742 % | 0,490866 |
| Historique Q1 (≤ 64) | 611 | 50,409 % | 0,601056 | 51,064 % | 0,610354 |
| Historique Q2 (≤ 96) | 566 | 57,420 % | 0,564887 | 58,304 % | 0,567348 |
| Historique Q3 (≤ 131) | 602 | 52,658 % | 0,592567 | 53,156 % | 0,595672 |
| Historique Q4 (> 131) | 575 | 46,435 % | 0,621975 | 45,913 % | 0,624627 |

Le collectif a un meilleur Brier dans les deux camps favoris et dans les quatre
quartiles de disponibilité historique. Il est moins bon en Brier dans le
quartile Elo Q3. L'accuracy reste inférieure à Elo dans la plupart des
groupes, mais le collectif la dépasse en Premier League, Ligue 1, Serie A et
La Liga.

### 1.6 Dégradations locales par rapport à Elo

Le rapport signale cinq groupes où le collectif est moins bon à la fois en
Brier et en log-loss :

| Dimension | Groupe | n | Brier collectif | Brier Elo | Log-loss collectif | Log-loss Elo |
|---|---|---:|---:|---:|---:|---:|
| Compétition | Angleterre Premier League | 346 | 0,630895 | 0,628797 | 1,047235 | 1,041039 |
| Compétition | Allemagne 3. Liga | 218 | 0,616145 | 0,608917 | 1,024398 | 1,015131 |
| Compétition | Pays-Bas Eredivisie | 203 | 0,597085 | 0,590579 | 1,000129 | 0,991442 |
| Résultat réel | Nul | 594 | 0,905980 | 0,871014 | 1,428680 | 1,371123 |
| Écart Elo | Q3 (≤ 182,4) | 588 | 0,608004 | 0,604788 | 1,015595 | 1,010754 |

La dégradation sur les nuls est la plus nette. Elle ne justifie pas un
coefficient correctif : la probabilité de nul doit être jugée sur son Brier et
son log-loss, pas sur le nombre de fois où elle devient argmax.

### 1.7 Conclusion de la phase 1

- **Conserver le modèle collectif comme modèle principal** : il bat
  significativement l'historique et reste la seule référence réellement
  entraînée sur les forces, la forme et les buts.
- **Conserver Elo comme référence comparative**, pas comme second modèle à
  fusionner.
- **Ne pas fusionner collectif et Elo** : aucun gain hors échantillon n'est
  démontré ; une fusion masquerait les dégradations locales.
- **Ne pas présenter le collectif comme supérieur à Elo** : le Brier et le
  log-loss sont meilleurs en points, mais les IC incluent zéro.

---

## 2. Match nul

### 2.1 Population et métriques

| Indicateur | Valeur |
|---|---:|
| Rencontres | 2 354 |
| Nuls réels | 594 (25,2336 %) |
| Probabilité moyenne prédite du nul | 23,7837 % |
| Écart moyen | −1,4499 point |
| Nul argmax | 1 fois |
| Probabilité maximale du nul | 33,813 % |
| p95 de la probabilité du nul | 29,8551 % |
| p99 de la probabilité du nul | 31,9272 % |
| Brier du nul | 0,187913 |
| Log-loss du nul | 0,562942 |
| ECE du nul (10 tranches) | 0,019752 |
| P(nul) moyen quand le résultat est nul | 24,3387 % |
| P(nul) moyen quand le résultat n'est pas nul | 23,5963 % |

La moyenne est proche, mais la distribution est trop étroite : le modèle
distingue peu les rencontres à fort potentiel de nul et ne place presque jamais
le nul en tête.

### 2.2 Table de fiabilité du nul

Tranches fixes, intervalles de confiance exacts sur la fréquence observée.

| Tranche prédite | n | P(nul) moyenne | Nuls observés | Écart (points) | IC95 observé | Lecture |
|---|---:|---:|---:|---:|---:|---|
| 0–15 % | 105 | 11,564 % | 10,476 % | −1,088 | [5,951 ; 17,791] % | compatible |
| 15–18 % | 100 | 16,561 % | 21,000 % | +4,439 | [14,166 ; 29,980] % | compatible |
| 18–21 % | 255 | 19,704 % | 23,922 % | +4,217 | [19,097 ; 29,520] % | compatible |
| 21–24 % | 613 | 22,678 % | 23,980 % | +1,302 | [20,769 ; 27,516] % | compatible |
| 24–27 % | 806 | 25,395 % | 27,295 % | +1,900 | [24,333 ; 30,473] % | compatible |
| 27–30 % | 372 | 28,235 % | 29,032 % | +0,797 | [24,653 ; 33,841] % | compatible |
| 30–33 % | 97 | 31,115 % | 25,773 % | −5,341 | [18,110 ; 35,283] % | compatible |
| 33–100 % | 6 | 33,354 % | 16,667 % | −16,687 | [3,005 ; 56,350] % | échantillon insuffisant |

Aucune tranche suffisamment peuplée ne rejette l'hypothèse de compatibilité au
seuil de l'intervalle. Cela ne prouve pas une bonne calibration locale : les IC
sont larges et la tranche 33–100 % ne contient que 6 rencontres.

### 2.3 Contextes de sous-estimation

Les groupes suivants sont signalés `sous_estimation` dans le rapport :

| Contexte | n | P(nul) prédite | Nuls observés | Écart |
|---|---:|---:|---:|---:|
| Écart Elo Q3 (≤ 182,4) | 588 | 24,103 % | 28,231 % | +4,128 pts |
| Total des lambdas Q4 (> 3,24) | 589 | 19,355 % | 24,278 % | +4,924 pts |
| Premier League | 346 | 23,529 % | 29,191 % | +5,662 pts |
| Eredivisie | 203 | 21,573 % | 27,586 % | +6,013 pts |

La sous-estimation apparaît dans les matchs équilibrés à niveau de buts élevé
et dans certaines compétitions. Elle n'est pas uniforme : La Liga, l'Italie
Serie A et la Bundesliga sont compatibles, et aucun contexte exploitable n'est
signalé en sur-estimation. Une correction globale du biais serait donc mal
ciblée.

### 2.4 Dixon-Coles

Le paramètre `rho` est estimé par maximum de vraisemblance borné
**[−0,20 ; +0,20]**, compétition par compétition, avec `rho=0` sous 200
rencontres. Sur les 2 354 rencontres :

- `rho` varie de **−0,14** à **+0,05**, médiane **−0,04**, 19 valeurs arrondies.
- Les formules vérifiées sont :
  - `tau(0,0) = 1 − λh·λa·rho`
  - `tau(1,0) = 1 + λa·rho`
  - `tau(0,1) = 1 + λh·rho`
  - `tau(1,1) = 1 − rho`
  - `tau` vaut 1 pour tous les autres scores.
- Cas médian : `λh=1,55155`, `λa=1,2513`, `rho=−0,04`.
  - `tau(0,0)=1,077658`, `tau(1,0)=0,949948`,
    `tau(0,1)=0,937938`, `tau(1,1)=1,04`.
  - Grille de 225 cellules, queue avant normalisation `1,37e−10`.
  - Somme après normalisation **1,0**.
  - `P(nul)` grille **0,258861982**, marché **0,258861982**, écart **0,0**.
- Sur toutes les rencontres, l'écart maximal entre `P(nul)` du marché et la
  grille est **0,0** ; l'écart CSV/grille maximal est **5,464952e−06**,
  expliqué par l'arrondi du CSV.
- Toutes les grilles sont complètes à la tolérance `1e−09` ; aucune masse de
  queue significative.

**Dixon-Coles : VALIDÉ.** Aucun coefficient n'a été modifié.

### 2.5 Calibration spécifique du 1X2

Découpage chronologique : **1 412** entraînement, **471** validation, **471**
test. La méthode est choisie sur la validation ; le test final n'est pas utilisé
pour choisir.

| Méthode | Log-loss validation | Log-loss test | Brier test | ECE nul test |
|---|---:|---:|---:|---:|
| Identity | 1,016442 | **1,018020** | **0,608952** | 0,017272 |
| Platt (nul) | **1,013595** | 1,018996 | 0,609411 | 0,026259 |
| Température | 1,018094 | 1,018871 | 0,609364 | **0,005260** |
| Vecteur | 1,015020 | 1,021242 | 0,610249 | 0,045156 |
| Isotonic (nul) | 1,024259 | 1,023078 | 0,612015 | 0,040090 |
| Multinomial | 1,017651 | 1,023101 | 0,610757 | 0,033413 |

Platt est la meilleure méthode sur la validation, avec un gain de log-loss de
**0,002847** sur Identity. Sur le test tenu à l'écart, Identity redevient
meilleure en log-loss (**1,018020** contre **1,018996**) et en Brier
(**0,608952** contre **0,609411**).

**Décision :** Platt n'est pas déployé. Le gain de validation n'est pas
confirmé hors échantillon. Identity reste la référence de production. La
température a le meilleur ECE du nul sur le test, mais un log-loss moins bon
qu'Identity ; elle n'est pas retenue non plus. Cette décision est conservatrice
et n'utilise pas le test pour choisir une méthode : elle refuse de déployer un
changement dont le gain n'est pas confirmé.

### 2.6 Conclusion de la phase 2

- Les probabilités de nul sont **globalement calibrées en moyenne**, pas
  finement discriminantes.
- Le nul reste argmax **1 fois sur 2 354** ; ce n'est pas un critère de
  qualité.
- Une calibration spécifique n'apporte **aucun gain confirmé** ; elle n'est
  pas adoptée.
- Aucun coefficient n'a été ajouté pour augmenter le nombre de nuls.

---

## 3. Intelligence individuelle

### 3.1 Population et identité

| Indicateur | Valeur |
|---|---:|
| Joueurs dans la table | 2 770 |
| Joueurs FPL identifiés | 674 |
| Lignes FPL | 7 910 |
| Profils avec minutes terminées | 461 |
| Profils ≥ 300 minutes | 286 |
| Profils ≥ 600 minutes | 186 |
| Profils avec équipe canonique | 461 |
| Profils avec appartenance confirmée | 461 |
| Joueurs avec identifiant externe | 2 770 |
| Joueurs avec appartenance confirmée (table) | 713 |

L'identité canonique est le `player_key` fournisseur. La règle est :

- **1,0** si identifiant externe **et** appartenance confirmée ;
- **0,8** si identifiant externe seul ;
- **0,5** sans identifiant externe.

Ce n'est pas une probabilité. Les 461 profils avec minutes ont tous une
appartenance confirmée, d'où `identity_confidence=1,0` pour ce sous-ensemble.

### 3.2 Fiabilité : trois notions séparées

La fiabilité **0,9** observée dans les lignes FPL est la **qualité déclarée de
la source FPL**, pas la confiance dans un joueur. Le profil expose séparément :

| Composante | Valeur observée | Signification |
|---|---|---|
| `identity_confidence` | 1,0 sur 461 profils | identité et appartenance confirmées |
| `source_quality` | 0,9 sur 461 profils | moyenne des fiabilités des lignes, ici FPL |
| `sample_reliability` | min 0,0007 ; P25 0,1205 ; médiane 0,2833 ; P75 0,4063 ; max 0,5595 | quantité de minutes, régularisée |
| `freshness_days` | 0–7 jours ; médiane 6 | fraîcheur de l'observation |
| `completeness` | 0,6667 sur 461 profils | champs disponibles dans le flux |
| `bounded_min` | identique à `sample_reliability` | borne conservatrice pour la fusion |

Formule de la fiabilité d'échantillon :

```text
n90 = minutes / 90
sample_reliability = n90 / (n90 + k)
k = 15 gardiens, 15 défenseurs, 12 milieux, 9 attaquants
```

Exemples : un attaquant à 600 minutes a `n90=6,667` et une fiabilité
`6,667/(6,667+9)=0,4255` ; un gardien à 600 minutes a `0,3077`. La
régularisation empêche 90 minutes isolées de produire une confiance élevée.

### 3.3 Évaluation par poste

Médianes par 90 minutes, joueurs avec au moins 300 minutes. Les métriques
absentes du flux FPL restent explicitement indisponibles.

| Poste | n ≥300 min | n ≥600 min | Minutes médianes | Taux de titularisation | Fiabilité médiane | Contribution médiane |
|---|---:|---:|---:|---:|---:|---:|
| Gardien | 22 | 19 | 990,0 | 100,00 % | 0,4231 | 0,0032 |
| Défenseur | 106 | 77 | 778,0 | 91,67 % | 0,3656 | 0,1051 |
| Milieu | 132 | 74 | 640,5 | 81,82 % | 0,3723 | 0,3058 |
| Attaquant | 26 | 16 | 727,5 | 90,91 % | 0,4731 | 0,5486 |

**Attaquants** (26 profils ≥300 min) : buts 0,3452/90, passes décisives
0,1357/90, xG 0,4340/90, xA 0,0454/90. Tirs, tirs cadrés et passes clés sont
absents du flux.

**Milieux** (132) : buts 0,1212/90, passes décisives 0,1331/90, xG 0,1323/90,
xA 0,1030/90, tacles 1,6777/90, récupérations 4,1566/90, contribution
défensive 7,9557/90.

**Défenseurs** (106) : xG 0,0442/90, xA 0,0470/90, tacles 1,5987/90,
dégagements 5,7082/90, récupérations 3,5431/90, contribution défensive
7,5165/90. Interceptions, duels gagnés et jeu aérien sont absents.

**Gardiens** (22) : arrêts 2,8091/90, buts encaissés 1,3182/90, xG encaissés
1,4900/90, clean sheets 0,2727/90. Le pourcentage d'arrêts et la qualité des
arrêts ne sont pas fournis.

### 3.4 Données manquantes

Sont absents du flux FPL utilisé : tirs, tirs cadrés, passes clés, duels
gagnés, duels aériens, erreurs, progression. La table `lineups` est vide et
seulement **18** événements de disponibilité existent au total ; aucun ne
couvre les rencontres de l'échantillon futur. Une absence d'information n'est
jamais convertie en disponibilité confirmée.

### 3.5 Rencontres futures

Rapport généré au cutoff `2026-11-29T21:26:54Z` :

| Mode | Nombre |
|---|---:|
| `individual_collective` | 35 |
| `collective_only` | 35 |
| `insufficient_data` | 10 |
| **Total examiné** | **80** |

Le chiffre **81** de la mesure antérieure n'est pas reproduit à ce cutoff ; le
rapport courant en examine 80. Les 80 rencontres couvrent 40 équipes et 209
joueurs dans un XI probable.

- `fusion_active` : **32** rencontres ;
- `fusion_inactive` : **48** ;
- compositions officielles : **0** ;
- événements de disponibilité dans l'échantillon : **0** ;
- joueurs avec contribution : **2 190**.

### 3.6 Fusion joueurs/équipes

Quatre scénarios sont distingués :

| Scénario | Rencontres |
|---|---:|
| Collectif seul | 80 |
| Collectif + joueurs disponibles | 50 |
| Collectif + XI probable | 35 |
| Collectif + composition officielle | **0** |

La fusion applique un changement relatif de capacité offensive, borné par la
fiabilité du XI :

```text
delta_attack = clip((capacité XI probable − capacité XI référence) / capacité référence)
               × fiabilité XI
```

Effets mesurés :

- différence moyenne de lambdas : **0,012813** but ;
- différence maximale : **0,065866** but ;
- 32 rencontres avec un changement non nul ;
- un XI identique à la référence produit `delta=0` par construction.

Contrôle de dépendance :

| Corrélation | Valeur |
|---|---:|
| `delta_attack` vs attaque collective | 0,0933 |
| capacité XI vs attaque collective | −0,0040 |
| joueurs couverts vs capacité XI | 0,9402 |

Une corrélation non nulle interdit de traiter les signaux comme indépendants.
La corrélation 0,9402 entre couverture et capacité est en grande partie
mécanique : plus un effectif est couvert, plus sa capacité estimée est stable.
Cela ne prouve ni double comptage causal ni gain.

**Gain prédictif : NON MESURABLE.** Aucune rencontre future n'a de résultat et
aucune rencontre historique ne possède de statistiques joueurs disponibles à
son cutoff. La fusion reste **BLOQUÉE PAR LES DONNÉES** ; elle n'est pas
présentée comme une amélioration.

### 3.7 Conclusion de la phase 3

L'analyse individuelle est exploitable comme **contexte descriptif** pour 35
rencontres, avec un XI explicitement probable. Elle ne peut pas encore
enrichir la prédiction de façon démontrée : il manque l'historique joueur au
cutoff, les compositions officielles et les statistiques de tir, de passes
clés et de duels. La distinction entre disponibilité confirmée et inconnue est
respectée.

---

## 4. Analyste IA

### 4.1 Mode par défaut

Le mode **déterministe** reste la valeur par défaut de l'API et de l'interface.
Le LLM est un mode **expérimental, non décisionnel**. Une réponse LLM non
validée n'est jamais publiée : elle est remplacée par le fallback déterministe
et le motif du rejet est affiché.

### 4.2 Architecture appliquée

Le contrat sépare :

1. collecte des informations MatchIQ ;
2. calcul des métriques ;
3. construction du contexte structuré ;
4. génération du texte ;
5. validation des affirmations ;
6. présentation finale.

Le LLM reçoit un `fact_sheet` borné. Il ne doit ni recalculer les probabilités,
ni inventer une composition, ni modifier une statistique, ni extrapoler une
blessure. Les valeurs du moteur sont injectées comme valeurs fiables.

### 4.3 Traçabilité

Les dix contrôles appliqués sont :

1. date exacte du coup d'envoi ;
2. décomptes de forme fournis ;
3. disponibilité non inventée ;
4. composition non inventée ;
5. statistiques tactiques présentes ;
6. cote certifiée ;
7. conflit de sources respecté ;
8. match terminé non présenté comme futur ;
9. xG présent ou explicitement indisponible ;
10. réponse non tronquée.

Les négations explicites sont acceptées : « sans inventer de blessure » et
« blessure non disponible » ne sont plus des faux positifs. Une affirmation
positive de blessure sans source reste refusée.

### 4.4 Tests adversariaux

**15 scénarios sur 15 sont VALIDÉS** :

joueur inexistant, blessure inexistante, mauvaise date, mauvaise équipe,
statistique volontairement fausse, composition non fournie, match terminé,
rencontre inconnue, cote périmée, deux sources contradictoires, informations
manquantes, réponse tronquée, négation explicite, donnée de blessure
indisponible, joueur et adversaire connus.

Le garde est couvert par **15 tests** dans
`backend/tests/test_analyst_traceability_guard.py` et **9 tests** d'endpoint
dans `backend/tests/test_analyst_and_sources.py`, soit **24 tests**.

### 4.5 Appels LLM réels

| Appel | Mode effectif | Validation | Motif | Total requête |
|---:|---|---|---|---:|
| 1 | `deterministic_fallback` | rejeté | disponibilité inventée | 36,664 s |
| 2 | `deterministic_fallback` | rejeté | disponibilité inventée | 25,575 s |
| 3 | `ollama_local` | validé | — | 11,807 s |
| 4 | `deterministic_fallback` | rejeté | réponse tronquée | 27,440 s |

Résultat : **1 validé sur 4 (25 %)**, **3 rejetés (75 %)**, **0 réponse
rejetée publiée**. Les rejets se répartissent en **1 hallucination de
disponibilité** et **2 troncatures**.

**Le LLM n'est pas factuellement fiable.** Le garde empirique est validé, mais
il est lexical et structurel : il bloque les affirmations non traçables connues,
il ne prouve pas l'absence de toute hallucination sémantique.

### 4.6 Performance

| Parcours | Mesure |
|---|---:|
| Rapport froid | 6 874,023 ms |
| Requête froide | 6 874,122 ms |
| Rapport chaud | 4 842,402–4 898,086 ms |
| Requête chaude | 4 842,526–4 898,194 ms |
| LLM seul | 6 985,359–29 820,235 ms |
| Validation | 0,403–3,263 ms |
| Fallback seul | 0,042–0,085 ms |
| Contexte | 358 782 octets |
| Rapport | 7 821 caractères |
| Réponse | 5 832 octets |
| Surcoût de sérialisation | 7,474–15,878 ms |

Profil du rapport froid :

| Étape | ms | Part |
|---|---:|---:|
| `unified_context` | 5 981,563 | 87,4 % |
| `pre_match_analysis` | 716,290 | 10,5 % |
| `strikerapi_automation` | 129,594 | 1,9 % |
| `odds_and_cache_enrichment` | 6,398 | 0,1 % |
| `lineup_availability` | 4,610 | 0,1 % |
| `load_match` | 0,992 | 0,0 % |
| `base_report` | 0,056 | 0,0 % |
| `recent_context_initial` | 0,510 | 0,0 % |
| `manual_odds` | 0,801 | 0,0 % |
| **Somme profil** | **6 840,814** | **100 %** |

Le mode déterministe n'est pas ralenti par le LLM : son coût est dominé par la
construction du contexte unifié. Le fallback lui-même est quasi instantané.

**Correction importante :** les 28,46 s précédemment attribuées au fallback
étaient le total d'une requête ayant attendu le LLM avant de basculer. Le
fallback seul est à **0,042–0,085 s** ; le LLM est à **7–30 s**. Une réponse
LLM validée reste à **11,807 s**, ce qui n'est pas interactif.

### 4.7 Conclusion de la phase 4

- Le mode déterministe reste le défaut.
- Le LLM reste accessible en mode expérimental contrôlé.
- Aucune réponse non vérifiée n'est publiée.
- La fonctionnalité n'est pas présentée comme un analyste factuellement fiable.
- La priorité d'optimisation est `unified_context`, pas le fallback.

---

## 5. Décisions et protection des mises

Le rapport `decision_integrity_final.json` est **VALIDÉ**.

**9 gardes sur 9** passent :

| Cas | Décision observée | Garde |
|---|---|---|
| Cote absente | `no_odds` | aucune value possible |
| Données insuffisantes | `avoid` | abstention |
| Probabilité trop faible | `avoid` | seuil de probabilité |
| Espérance négative | `no_value` | espérance insuffisante |
| Cote périmée | `no_value` | cote périmée |
| Marge absente | `no_value` | probabilité de marché incomplète |
| Calibration non validée | `value_unconfirmed` | verification humaine requise |
| Calibration sans gain | `value_unconfirmed` | aucun gain hors échantillon |
| Calibration validée avec gain | `value_candidate` | seul cas autorisant un candidat |

Marchés validés : `away_win`, `home_win`.  
Marchés `value_eligible` : **aucun**.  
Méthode de calibration de production : `identity`.

La publication d'une value est donc bloquée, même lorsqu'une cote existe. Le
nombre de recommandations n'est pas utilisé comme mesure de qualité.

État des données au moment du rapport :

| Indicateur | Valeur |
|---|---:|
| Rencontres historiques | 31 885 |
| Rencontres | 4 433 |
| Rencontres futures | 970 |
| Compositions officielles | 0 |
| Événements de disponibilité | 18 |
| Matchs à cote périmée | 15 |
| Prédictions réglées | 14 502 |
| Statut de santé | `critical` |
| Matchs passés sans score | 2 034 |

Le système peut s'abstenir et le fait. Aucune cote réelle n'a été suivie :
CLV et ROI ne sont pas mesurables. Aucun pari réel n'a été placé.

---

## 6. Interface

Vérification sur le serveur de test `127.0.0.1:8021`, page chargée, navigation
parcourue, aucun message console capturé.

### 6.1 Analyste IA

- `#chat-mode` est présent ;
- valeur par défaut : `deterministic` ;
- options : « Déterministe (par défaut) » et « LLM expérimental (contrôlé) » ;
- le statut utilise les libellés `déterministe`, `LLM validé` et
  `repli déterministe après rejet` ;
- en cas de rejet, le motif est ajouté au statut ;
- les limites et le fallback sont visibles.

Le libellé « LLM validé » qualifie **la réponse contrôlée**, pas le modèle : le
rapport de factualité indique que le LLM n'est pas fiable dans 3 cas sur 4.

### 6.2 Niveaux d'analyse

La page « Intelligence unifiée » distingue :

- le mode utilisé ;
- le XI de référence et le XI probable ;
- les contributions mesurées ;
- les probabilités du serveur ;
- les champs indisponibles ;
- les effectifs couverts ;
- les contextes individuels et collectifs ;
- la source FPL et la fraîcheur ;
- les limites et les décisions.

Aucune composition n'est présentée comme officielle lorsque `lineups=0`. Une
rencontre sans profils n'est pas affichée comme une fusion complète.

Les KPI de couverture de cette page comptent les contextes **persistés** dans
`match_analysis_context` (2 individuels et 35 collectifs au moment du test),
alors que le rapport de fusion recalcule 80 rencontres à la volée. Ce sont deux
populations différentes ; le nombre 32 de fusions actives appartient au rapport
de fusion, pas aux KPI persistés.

### 6.3 Limite du test navigateur

Aucun message n'a été envoyé depuis l'interface : `sendChat` peut déclencher
l'automatisation StrikerAPI après confirmation, et aucun appel payant n'est
autorisé. Le parcours visuel du rejet et du fallback n'a donc pas été exécuté
dans le navigateur ; il a été vérifié par les appels API et les tests du garde.
Le test navigateur est **PARTIELLEMENT VALIDÉ**.

---

## 7. Tests, contrôles et reproductibilité

### 7.1 Suite complète

| Contrôle | Résultat |
|---|---|
| `pytest -q` | **613 passed**, 1 warning, 6,53 s |
| Tests de décision ciblés | **47 passed**, 0,19 s |
| Tests Analyste (garde + endpoint) | **24 passed**, 0,82 s |
| Tests profils/fusion | **5 passed** |
| Script `final_benchmark.py` | exit 0, métriques globales identiques, delta ponctuel corrigé |
| Script `final_draw_analysis.py` | exit 0, Dixon-Coles VALIDÉ |
| `compileall backend` | exit 0 |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | **0 violation** |
| `git diff --check` | exit 0 |
| Rapports JSON | tous parsables |

Le warning est la dépréciation `anyio.abc.BlockingPortal` dans Starlette ; il
n'affecte pas les résultats.

### 7.2 Reproductibilité du bootstrap

- fichier source : `.tmp/backtest_strict_out/predictions.csv` ;
- 2 354 rencontres évaluées sur 2 904 candidates ; 550 écartées (507
  abstentions d'historique, 23 identités non résolues, 20 historiques
  insuffisants) ;
- cutoff strictement antérieur au coup d'envoi ;
- graine `20261129` ;
- 3 000 tirages ;
- rééchantillonnage par rencontre ;
- Elo reconstruit avec `k=20`, avantage domicile `60`, taux de nul historique
  expansif borné.

### 7.3 Reproductibilité de la calibration du nul

- découpage 60/20/20 ;
- 1 412 / 471 / 471 ;
- paramètres ajustés uniquement sur l'entraînement ;
- méthode choisie sur validation ;
- test final lu après la sélection ;
- aucune méthode déployée sans gain confirmé.

### 7.4 Reproductibilité des profils

Cutoff des profils : `2026-11-29T12:00:00Z`. Règle : `available_at <= cutoff` et
`kickoff + 120 min <= cutoff`. Aucune statistique d'un match non terminé n'est
utilisée. `historical_backtest_players=0` : aucun profil historique n'est
disponible pour le backtest.

### 7.5 Commandes

```bash
cd ~/MatchIQ
git status
PYTHONPATH=. .venv/bin/python -m pytest -q
PYTHONPATH=. .venv/bin/python -m pytest -q \
  backend/tests/test_matchiq_v3_decision.py \
  backend/tests/test_betting_safety.py \
  backend/tests/test_matchiq_v4_temporal_strict.py
.venv/bin/python -m compileall -q backend
.venv/bin/python .tmp/final_benchmark.py
.venv/bin/python .tmp/final_draw_analysis.py
.venv/bin/python .tmp/player_audit.py
.venv/bin/python .tmp/player_fusion.py
```

Les scripts `.tmp` utilisent la base locale et les paramètres courants ; ils ne
font aucun appel fournisseur.

---

## 8. Rapports produits

| Rapport | Statut | Contenu |
|---|---|---|
| `reports/matchiq_v4/model_benchmark_paired.json` | **PARTIELLEMENT VALIDÉ** | 2 354 rencontres, 3 000 tirages appariés, stabilité, dégradations locales |
| `reports/matchiq_v4/model_draw_analysis.json` | **PARTIELLEMENT VALIDÉ** | fiabilité du nul, contextes, Dixon-Coles, calibration 60/20/20 |
| `reports/matchiq_v4/player_intelligence_audit.json` | **PARTIELLEMENT VALIDÉ** | 2 770 joueurs, 461 profils, fiabilité séparée, postes, données manquantes |
| `reports/matchiq_v4/player_fusion_evaluation.json` | **BLOQUÉ PAR LES DONNÉES** | 80 rencontres, 32 fusions actives, dépendance, absence de gain mesurable |
| `reports/matchiq_v4/ai_analyst_factuality.json` | **PARTIELLEMENT VALIDÉ** | 10 contrôles, 15 scénarios adversariaux, 4 appels, 1 validé |
| `reports/matchiq_v4/ai_analyst_performance.json` | **PARTIELLEMENT VALIDÉ** | froid/chaud, LLM, validation, fallback, contexte, sérialisation |
| `reports/matchiq_v4/decision_integrity_final.json` | **VALIDÉ** | 9 gardes, 47 tests, marchés éligibles vides, état des données |

Sous-statuts :

- Dixon-Coles : **VALIDÉ** ;
- garde adversarial : **VALIDÉ** ;
- décisions : **VALIDÉ** ;
- fusion prédictive : **BLOQUÉ PAR LES DONNÉES** ;
- rentabilité : **NON TESTÉ** ;
- interface navigateur : **PARTIELLEMENT VALIDÉ**.

---

## 9. Limites et problèmes ouverts

1. **Aucune supériorité statistique sur Elo.** Le collectif est meilleur en
   Brier et log-loss en points, mais les IC incluent zéro. Ne pas le présenter
   comme supérieur.
2. **Nul peu discriminant.** La moyenne est proche, mais le nul n'est presque
   jamais argmax et les probabilités extrêmes sont mal différenciées. Aucune
   correction n'est déployée.
3. **Fusion non démontrée.** Aucun historique joueur au cutoff, aucune
   composition officielle, aucun résultat futur. Le gain prédictif n'est pas
   mesurable.
4. **Statistiques individuelles incomplètes.** Tirs, tirs cadrés, passes clés,
   duels, jeu aérien et progression sont absents. Les évaluations par poste
   sont partielles.
5. **LLM non fiable.** 1 appel sur 4 validé. Le garde bloque les cas connus,
   pas toute hallucination sémantique.
6. **Latence froide.** 6,87 s par requête déterministe froide, dominée par
   `unified_context` (5,98 s). Le fallback n'est pas le goulot.
7. **Données critiques.** 2 034 matchs passés sans score, 970 matchs futurs,
   0 composition officielle, 18 événements de disponibilité, 15 cotes
   périmées.
8. **Pas de cotes réelles suivies.** CLV et ROI non mesurables. Aucune
   rentabilité revendiquée.
9. **Conditions d'utilisation non figées** pour ESPN, API-Football,
   KickoffAPI et StrikerAPI. Budget StrikerAPI incohérent
   (`known_remaining=484`, `monthly_cap=300`).
10. **Incohérence temporelle de données** : des matchs terminés ont un coup
    d'envoi futur (ex. Elche–Atlético). L'analyse pré-match est refusée, mais la
    source doit être corrigée.
11. **Test navigateur partiel** : l'envoi de chat n'a pas été déclenché pour ne
    pas risquer une automatisation payante.

---

## 10. Conclusion

MatchIQ 4.0 est **plus sûr et mieux mesuré**, pas un générateur de pronostics
qui répond systématiquement.

- Le moteur collectif reste le modèle principal et bat significativement
  l'historique.
- Elo reste une référence : aucune supériorité du collectif n'est démontrée.
- Le nul est globalement calibré en moyenne, mais peu discriminant ; aucune
  calibration n'est déployée sans gain confirmé.
- L'intelligence individuelle enrichit le contexte de 35 rencontres, sans gain
  prédictif démontré.
- La fusion est bloquée par l'absence de données historiques joueurs et de
  compositions officielles.
- Le LLM reste expérimental ; le fallback déterministe est rapide et factuel.
- Les décisions sont protégées : aucun marché n'est `value_eligible`, et le
  système sait s'abstenir.

**Aucun commit, push, déploiement, appel payant, achat ou pari réel n'a été
effectué.**
