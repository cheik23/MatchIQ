# MatchIQ 3.3 — consolidation et validation finale

Date : 2026-11-29. Base locale : `backend/matchiq.sqlite3`.
Aucun déploiement, aucun paiement, aucun pari automatique, aucune suppression
d'historique, aucun commit.

Cette consolidation part des modules 3.2 sans les reconstruire. Elle vérifie
trois choses : les absences sont-elles réellement utilisées, les décisions sont-elles
recalculables, et les affirmations statistiques sont-elles soutenables.

## 1. Résumé exécutif

| Point | Résultat vérifié |
|---|---|
| Absences | 18 événements sources, tous inclus dans le contexte horodaté ; 8 modifient les probabilités Everton–Liverpool, 10 sont visibles mais ne peuvent pas modifier un effectif sans profils joueurs |
| Anciennes prédictions | 6 lignes du 28/11 22:57 conservées ; les nouvelles analyses créent des versions de contexte, elles ne réécrivent pas les anciennes |
| Décision Everton | EV +25,02 %, edge brut +5,335 pt, edge sans marge +6,017 pt, Pinnacle 3,303 % |
| Cotes | 1 390 snapshots sur 15 rencontres et 9 bookmakers ; les 467 snapshots antérieurs sont intacts |
| Joueurs | 8 020 statistiques liées et confirmées ; les 20 probables + 20 non résolues sont devenues 40 confirmées, puis 40 profils complétés sans statistique inventée |
| Modèles | 2 354 rencontres comparées ; fusionné vs collectif : Brier +0,000010, IC95 [−0,000035 ; +0,000054] → aucune supériorité démontrée |
| Interface | 8 cartes chargées, colonnes brute/sans marge, formules, absences datées, verdicts validés/expérimentaux, 4 rencontres sans sélection |
| Cron | 6 tâches auditées séparément ; verrou exclusif testé ; rapports JSON écrits ; aucune tâche réseau complète lancée sans `--apply` |
| Validation | **533 tests passés**, `compileall` ok, `PRAGMA integrity_check` = `ok`, aucune violation de clé étrangère |

## 2. Absences et disponibilités

### 2.1 Les 18 événements

| Rencontre | Équipe | Nb | Types | Statut | Source | Observation | Validité |
|---|---|---:|---|---|---|---|---|
| Everton–Liverpool | Everton | 1 | suspension | confirmé | API-Football | 2026-11-29 06:54:12 UTC | 2026-11-29 → 2026-11-29 |
| Everton–Liverpool | Liverpool | 7 | blessures | confirmé | API-Football | 2026-11-29 06:54:12 UTC | 2026-11-29 → 2026-11-29 |
| Udinese–Fiorentina | Udinese | 5 | blessures | confirmé | API-Football | 2026-11-29 06:53:59 UTC | 2026-11-29 → 2026-11-29 |
| Udinese–Fiorentina | Fiorentina | 5 | blessures | confirmé | API-Football | 2026-11-29 06:53:59 UTC | 2026-11-29 → 2026-11-29 |

Total : **18** ; 8 Everton, 10 Udinese/Fiorentina ; 1 suspension, 17 blessures ;
**18 confirmées, 0 incertaine**.

Les événements ont été résolus vers l'identité canonique de l'équipe même quand
le fournisseur écrivait `team:udinese` ou `team:fiorentina`. Les 5 événements
Udinese et les 5 événements Fiorentina apparaissent désormais avec
`resolved_team_id` correct.

Limite d'identité : les 8 événements Everton ont un nom joueur dans `players`.
Les 10 événements italiens ont une clé fournisseur mais **aucun profil joueur
local** ; aucun nom n'a été fabriqué. Ils sont donc dans le contexte, mais pas
dans un effectif pondéré.

### 2.2 Coupure temporelle

Règle appliquée : `observed_at <= as_of`, puis
`start_date <= jour_du_match <= end_date` (ou `end_date IS NULL`).
`as_of` est l'heure exacte de l'analyse, pas le début du mois.

Vérification :

- Udinese–Fiorentina à `2026-11-29T06:00:00Z` : 0 absence.
- Udinese–Fiorentina à `2026-11-29T10:30:00Z` : 10 absences.
- Everton–Liverpool à `06:50` : 0 absence ; à `07:30` : 8 absences.

Une information observée après une analyse ne peut donc pas entrer dans cette
analyse. L'ancienne prédiction Everton du 28/11 22:57 reste en base avec ses
probabilités d'origine ; aucune ligne n'a été mise à jour.

### 2.3 Impact réel sur les probabilités

Comparaison à contexte identique, absences neutralisées uniquement pour l'audit
(`ignore_availability=True`) :

| Everton–Liverpool | Avec absences | Sans absences | Δ |
|---|---:|---:|---:|
| λ domicile | 1,1166 | 1,0819 | +0,0347 |
| λ extérieur | 1,5652 | 1,5796 | −0,0144 |
| P(domicile) | 26,6579 % | 25,5500 % | **+1,108 pt** |
| P(nul) | 26,1225 % | 26,0537 % | +0,069 pt |
| P(extérieur) | 47,2196 % | 48,3963 % | −1,177 pt |

La suspension de Tarkowski pèse côté Everton, mais les 7 absences de Liverpool
pèsent davantage : le modèle remonte légèrement la probabilité domicile. Ce
résultat est **descriptif sur une rencontre**, pas une preuve de gain.

Pour Udinese–Fiorentina, les 10 absences sont bien présentes dans le contexte,
mais le mode reste `collective_only` : `team_pool` ne trouve aucun profil pour
ces deux équipes, donc les λ restent `1,1454 / 1,4258` avec ou sans absences.
Forcer un impact aurait exigé d'inventer des joueurs ou des minutes. Ce point
est une limite, pas une amélioration simulée.

### 2.4 Versions d'analyse

`match_analysis_context_versions` conserve le payload complet, `inputs_hash`,
`as_of`, la couverture et le modèle. Le hash sémantique ignore les simples
horodatages de rafraîchissement (`as_of`, `created_at`, `updated_at`) : deux
analyses successives sans changement de fond réutilisent la même version.

Vérification : deux appels Everton à 07:46 et 07:47 réutilisent la version 36
et le même hash. Une modification des absences crée une nouvelle version.

La base contient 48 versions pour 18 rencontres, dont des versions historiques
produites avant cette déduplication ; **aucune n'a été supprimée**.

## 3. Audit mathématique de `decision.py`

### 3.1 Formules

Pour une cote décimale `o`, une probabilité modèle `p` et une probabilité sans
marge `f` :

```text
p_brute          = 1 / o
marge            = somme(1 / o_i) - 1
p_sans_marge     = (1 / o) / (1 + marge)
edge_brut        = p - p_brute
edge_sans_marge  = p - f
EV               = p * o - 1
Kelly            = max(0, (p*o - 1) / (o - 1)), plafonné à 5 %
```

`edge_percent` reste un alias historique de `edge_sans_marge`. Les champs
distincts sont maintenant `implied_probability_gross`, `market_probability`,
`edge_gross_percent`, `edge_fair_percent` et `expected_value_per_unit`.

### 3.2 Everton–Liverpool, Pinnacle

Cote Pinnacle : 4,69 / 4,08 / 1,74.

| Issue | 1/cote | Sans marge | Marge |
|---|---:|---:|---:|
| Domicile | 21,3220 % | 20,6402 % | — |
| Nul | 24,5098 % | 23,7261 % | — |
| Extérieur | 57,4713 % | 55,6337 % | — |
| **Total** | **103,3030 %** | **100,0000 %** | **3,3030 %** |

Décision domicile :

- `p_modèle = 26,6574 %`
- `p_brute = 21,3220 %`
- `p_sans_marge = 20,6402 %`
- `edge_brut = +5,335 pt`
- `edge_sans_marge = +6,017 pt`
- `EV = 0,266574 × 4,69 − 1 = +25,0232 %`
- Kelly plafonné : 5,00 %
- Verdict : `value_candidate`, modèle calibré, **non garanti**.

La cote Pinnacle 4,69 est la meilleure cote domicile. Le nul 4,36 vient de
1xBet (marge 1,399 %) et l'extérieur 1,80 de Betano (marge 2,3792 %). Il n'y a
donc **pas de marge globale unique** : chaque `fair` est calculé avec le
bookmaker qui a publié cette cote. Le champ `devig` global est nul pour un jeu
mixte ; `margin_by_side` expose les trois marges réelles.

Le script reproductible `scripts/matchiq_v3_math_audit.py` vérifie les 5
contrôles et les 9 bookmakers. Résultat : `checks_ok: true`. Rapport :
`reports/matchiq_v3_recovery/math_audit_everton.json`.

### 3.3 Garde-fous

- Cote absente → `no_odds`, aucune valeur.
- Cote périmée → `no_value`, raison `cote_perimee`, verdict `stale_odds`.
- Probabilité sans marge absente → `no_value`, raison
  `probabilite_sans_marge_absente`.
- Probabilité modèle trop faible → `avoid`.
- Mode `insufficient_data` ou `abstain` → aucune valeur.
- Marché non calibré → au mieux `value_unconfirmed`, jamais `value_candidate`.
- Une saisie manuelle fraîche est prioritaire sur une collecte API équivalente ;
  une cote périmée ne gagne jamais contre une cote fraîche.

## 4. Couverture des cotes

| Indicateur | Avant 3.3 | Après 3.3 |
|---|---:|---:|
| Snapshots | 467 | **1 390** |
| Rencontres | 5 | **15** |
| Bookmakers | 9 | **9** |
| Snapshots antérieurs conservés | — | **467** |
| Nouveaux snapshots | — | **923** |
| Saisies manuelles Winamax | 0 | **0** (aucune à préserver) |

Marchés collectés : `1x2`, `btts`, `double_chance`, `over_under`.
La collecte n'a enregistré que les marchés réellement retournés ; aucun marché
n'a été complété par déduction.

Nouvelles rencontres collectées le 29/11 : Auxerre–Marseille, Sassuolo–Napoli,
Crystal Palace–Hull, Fulham–Bournemouth, Toulouse–Rennes, puis cinq autres
rencontres des cinq grands championnats. Dernière capture :
`2026-11-29T07:48:59Z`.

Le script `matchiq_v3_odds.py` accepte maintenant `--skip-covered` : il cherche
d'abord les rencontres non couvertes, puis rafraîchit les plus anciennes si
toutes le sont. La tâche cron `odds` utilise ce mode.

Limites : 15 rencontres sur 1 145 fixtures futures ; l'offre API gratuite ne
permet pas d'aller au-delà de la fenêtre 28–30/11/2026 ; aucune cote historique
n'a été inventée ; aucune cote manuelle n'existe actuellement.

## 5. Intelligence individuelle

### 5.1 Liaisons

| État | Avant | Après |
|---|---:|---:|
| Statistiques liées confirmées | 7 980 | **8 020** |
| Probables | 20 | **0** |
| Non résolues | 20 | **0** |
| Lignes de statistiques | 7 980 | **8 020** |

Les 40 lignes Preston/Stoke correspondent à la fixture fournisseur
`fx_kF5gD8LULz8d` (`fixtureId` 1563235). Le mapping a été confirmé par
l'identifiant exact, la paire d'équipes normalisée et l'horaire, malgré
l'inversion domicile/extérieur du fournisseur. Les 40 liens sont maintenant
`confirmed` : 20 Preston + 20 Stoke.

Le mapping fournisseur global reste 117 confirmés / **6 non résolus** ; ces 6
ne sont pas forcés.

### 5.2 Profils complétés sans invention

Les 40 joueurs existaient déjà comme profils, mais 39 avaient
`canonical_team_id = NULL` et un avait une équipe erronée. Le script
`matchiq_v3_backfill_kickoff_profiles.py` a utilisé uniquement :

- le `raw_json` KickoffAPI déjà stocké ;
- le nom d'équipe du fournisseur ;
- le poste `games.position` du fournisseur ;
- le registre d'identités local.

Résultat : 40/40 profils rattachés, 20 Preston et 20 Stoke, 0 rejet.
Aucune statistique, minute ou blessure n'a été inventée. Ces profils ne
contiennent qu'une rencontre observée : leur fiabilité est faible et ils ne
doivent pas être présentés comme des profils de saison complets.

### 5.3 Combien de rencontres changent réellement ?

- Backtest 3.2 : 25 rencontres sur 2 354 (1,06 %) ont un ajustement individuel
  non nul ; 2 329 sont inchangées. Déplacement maximal de probabilité : 1,60 pt.
- Absences live : 1 rencontre sur 2 (Everton) modifie les probabilités ; les 10
  absences italiennes ne le peuvent pas faute de profils.
- Compositions officielles : **0** ; aucune fusion de composition confirmée.

La fusion n'est donc pas activée artificiellement : 25 ajustements seulement,
et le sous-groupe est trop petit pour conclure.

## 6. Comparaison des modèles

Échantillon commun : **2 354 rencontres**, 31 730 lignes dédupliquées,
fenêtre 365 jours. Aucune donnée postérieure au coup d'envoi ; contrôles de
fuite : 0 historique après kickoff, 0 `as_of` incohérent, 0 profil après kickoff.

| Modèle | Brier | Log Loss | Accuracy |
|---|---:|---:|---:|
| Ancien moteur | 0,6129 | 1,0233 | 49,92 % |
| Collectif | 0,5953 | 0,9974 | 51,70 % |
| Fusionné | 0,5953 | 0,9974 | 51,70 % |

Bootstrap apparié, 2 000 tirages, graine 20261129 :

| Comparaison | Δ Brier | IC95 Brier | Δ Log Loss | IC95 Log Loss |
|---|---:|---|---:|---|
| Fusionné − Collectif | +0,000010 | [−0,000035 ; +0,000054] | +0,000014 | [−0,000047 ; +0,000072] |
| Fusionné − Ancien | −0,017610 | [−0,024226 ; −0,011056] | −0,025833 | [−0,035600 ; −0,016384] |
| Collectif − Ancien | −0,017620 | [−0,024219 ; −0,011102] | −0,025847 | [−0,035635 ; −0,016375] |

**Conclusion** : sur cet échantillon, le collectif et le fusionné améliorent
l'ancien moteur ; le fusionné **n'améliore pas** le collectif de façon
détectable. Aucun modèle n'est déclaré supérieur pour le futur.

### 6.1 Par compétition (n ≥ 50)

| Compétition | n | Brier ancien | Brier collectif | Brier fusionné | Log Loss fusionné | Accuracy fusionné |
|---|---:|---:|---:|---:|---:|---:|
| Premier League | 346 | 0,6563 | 0,6309 | 0,6310 | 1,0473 | 46,24 % |
| Serie A | 291 | 0,5965 | 0,5709 | 0,5709 | 0,9629 | 56,70 % |
| La Liga | 267 | 0,6139 | 0,5942 | 0,5942 | 1,0007 | 52,43 % |
| Bundesliga | 220 | 0,6138 | 0,5812 | 0,5812 | 0,9805 | 52,27 % |
| 3. Liga | 218 | 0,6009 | 0,6161 | 0,6161 | 1,0244 | 50,00 % |
| Ligue 1 | 207 | 0,6193 | 0,5942 | 0,5942 | 0,9926 | 53,62 % |
| Primeira Liga | 205 | 0,5767 | 0,5569 | 0,5569 | 0,9412 | 53,66 % |
| Eredivisie | 203 | 0,6255 | 0,5971 | 0,5971 | 1,0001 | 51,72 % |
| Serie B | 128 | 0,6285 | 0,6186 | 0,6186 | 1,0275 | 45,31 % |
| Brésil Serie A | 116 | 0,6184 | 0,6091 | 0,6091 | 1,0155 | 48,28 % |
| League One | 74 | 0,5072 | 0,4983 | 0,4983 | 0,8626 | 67,57 % |

Le collectif est meilleur que l'ancien dans 9 compétitions sur 11 ; 3. Liga est
la contre-performance visible. Ces résultats ne sont pas des garanties.

### 6.2 Par marché

1N2 : le marché domicile/nul/extérieur est décomposé en trois marchés binaires
sur le même échantillon.

| Marché | Brier collectif/fusionné | Log Loss | Accuracy | Brier ancien |
|---|---:|---:|---:|---:|
| Victoire domicile | 0,2175 | 0,6244 | 64,74 % | 0,2266 |
| Match nul | 0,1879 | 0,5629 | 74,77 % | 0,1892 |
| Victoire extérieur | 0,1899 | 0,5608 | 70,90 % | 0,1971 |

Marchés supplémentaires évalués par le backtest, pour le fusionné uniquement :

| Marché | n | Brier | Log Loss | Accuracy |
|---|---:|---:|---:|---:|
| Plus de 2,5 buts | 2 354 | 0,2451 | 0,6829 | 57,05 % |
| Les deux marquent | 2 354 | 0,2446 | 0,6826 | 57,82 % |

### 6.3 Calibration

| Tranche de probabilité | n | Réussite observée |
|---|---:|---:|
| 30–40 % | 346 | 36,42 % |
| 40–50 % | 893 | 46,02 % |
| 50–60 % | 603 | 53,07 % |
| 60–70 % | 314 | 65,29 % |
| 70–80 % | 133 | 75,94 % |
| 80–90 % | 57 | 84,21 % |
| 90–100 % | 8 | 75,00 % |

Calibration globalement proche, mais la tranche 90–100 % est trop petite (8)
pour conclure ; elle est sous-confiance observée.

### 6.4 Apport des absences et compositions

- Absences : 18 événements, 2 rencontres, 8 avec effet numérique. Aucun apport
  statistique généralisable ne peut être calculé avec deux rencontres.
- Compositions : 0 composition officielle ; aucune mesure d'apport possible.
- Le backtest 3.2 comptait 25 rencontres avec ajustement individuel ; l'IC du
  fusionné vs collectif contient zéro. L'apport des compositions n'est donc
  **pas démontré**.
- Les 40 profils complétés après le backtest n'ont pas été réévalués dans une
  nouvelle exécution complète : le backtest de référence reste celui du 29/11
  08:09. Une nouvelle comparaison devra être relancée avant toute conclusion
  sur ces 40 joueurs.

## 7. Interface

Vérification navigateur sur `http://127.0.0.1:8013/` (session locale, aucun
déploiement) :

- 8 rencontres chargées, 2 candidats valeur, 1 à surveiller, 4 sans sélection.
- Chaque carte affiche : modèle, mode, cotes fraîches, calibration partielle,
  cote, marge, bookmaker, implicite brute, implicite sans marge, edge brut,
  edge sans marge, EV et verdict.
- La carte Everton affiche 26,7 % modèle, 4,690 Pinnacle, 3,30 % de marge,
  21,3 % brute, 20,6 % sans marge, +5,33 pt brut, +6,02 pt sans marge, +25,0 % EV.
- Les formules sont affichées sous le tableau.
- Les absences sont dans un bloc daté : analyse, date du match, source,
  observation, validité et statut de confiance.
- Les marchés sans cote restent visibles en `NO ODDS` / `AVOID`; les rencontres
  sans recommandation restent dans la section dédiée.
- Les probabilités validées et expérimentales sont distinguées par
  `VALUE CANDIDATE` / `VALUE UNCONFIRMED` et par le badge de calibration.

Limite observée : l'appel `/api/v3/decisions/upcoming?limit=8` a mis environ
29 secondes sur cette base locale ; l'interface affiche l'attente. Aucune
capture d'écran n'a été produite ; la vérification est textuelle/DOM.

## 8. Automatisation et WSL

### 8.1 Les six tâches

| Tâche | Fréquence | Audit |
|---|---|---|
| `fixtures` | 05:30 quotidien | dry-run `ok` |
| `results` | 06:00 quotidien | plan : 2 535 reçus, 37 mises à jour, 1 ambigu, 0 conflit ; non appliqué |
| `standings` | 07:00 quotidien | dry-run `ok` |
| `odds` | toutes les 6 h | dry-run `ok` ; collecte réelle faite séparément (923 snapshots) |
| `availability` | toutes les 3 h, J-36 h | dry-run `ok` |
| `links` | lundi 04:30 | exécuté : 8 020 liens confirmés, 117 mappings confirmés / 6 non résolus |

Les six commandes ont été lancées séparément ; chacune a écrit un rapport
`reports/matchiq_v3_recovery/automation-<task>-<timestamp>.json` et rendu le
code 0 en mode dry-run. `links` écrit réellement (tâche locale sans réseau).

Un essai cron réel a ensuite été effectué avec une entrée temporaire `* * * * *`
retirée immédiatement après : la tâche `links` a démarré à
`2026-11-29T08:19:02Z`, terminé à `08:19:16Z`, écrit
`automation-links-20261129T081902Z.json` et confirmé 8 020 liens. La crontab a
été restaurée à ses 8 lignes. Le fichier `cron.log` n'existe pas encore parce
que les tâches planifiées réelles n'ont pas encore atteint leur prochaine
échéance ; cela ne signifie pas que cron est arrêté (service actif, essai
ci-dessus exécuté).

### 8.2 Verrous et erreurs

- Verrou par tâche : `.matchiq-locks/<task>.lock`, création `O_EXCL`.
- Un deuxième lancement simultané retourne `{"status":"locked"}` sans exécuter.
- Un verrou de plus de 6 heures est considéré comme orphelin et repris.
- Test automatisé ajouté : acquisition, refus du second lancement, reprise d'un
  verrou de 7 heures, nettoyage.
- Le bloc `try/except/finally` écrit `status: error` et libère le verrou ; le
  code de sortie est 1 en cas d'erreur. Le chemin d'erreur a été forcé par un
  test unitaire (`RuntimeError` simulée) : rapport `status: error`, message
  conservé, verrou supprimé.

### 8.3 Conditions WSL

Le cron actuel dépend de la machine :

- WSL doit être démarré et le service cron actif ;
- le PC ne doit pas être en veille à l'heure prévue ;
- `crontab -l` doit contenir les six lignes de `scripts/matchiq_v3_crontab.txt` ;
- `SHELL`, `PATH` et le répertoire projet sont fixés dans la crontab ;
- les quotas API et le journal `reports/matchiq_v3_recovery/cron.log` doivent
  être surveillés ;
- un redémarrage de Windows/WSL ne rejoue pas les tâches manquées.

### 8.4 Architecture future, sans déploiement

Préparation documentaire uniquement :

1. séparer l'ordonnanceur du PC (cron hébergé, système de jobs managé ou
   planificateur cloud) ;
2. base persistante gérée et stockage objet pour les snapshots ;
3. file de tâches idempotentes avec clé `(tâche, fenêtre)` et verrou distribué ;
4. secrets dans un coffre, jamais dans le dépôt ;
5. rapports et métriques exportés, alertes sur échec/retard ;
6. mêmes commandes CLI, mêmes rapports, aucune dépendance à WSL.

Aucun service n'a été souscrit, aucune infrastructure n'a été créée.

## 9. Validation et limites

### 9.1 Vérifications exécutées

```text
compileall backend scripts                    → rc 0
pytest backend/tests -q                       → 533 passed, 1 warning
PRAGMA integrity_check                        → ok
PRAGMA foreign_key_check                      → aucune ligne
```

La référence 3.2 de 516 tests est conservée ; 17 tests ont été ajoutés
(mathématiques, snapshots/bookmakers, coupure temporelle, alias, versions,
priorité manuelle, verrou d'automatisation).

### 9.2 Limites explicites

1. **10 absences sans profils** : Udinese/Fiorentina sont dans le contexte mais
   ne modifient pas les λ ; aucun joueur n'a été inventé.
2. **0 composition officielle** : la fusion repose sur des XI probables, pas sur
   des compositions confirmées.
3. **40 profils à une seule rencontre** : renseignés après le backtest, fiabilité
   faible ; aucune supériorité statistique n'en est déduite.
4. **6 mappings fournisseur non résolus** : ils restent `unresolved`.
5. **Couverture limitée** : 15 rencontres, 9 bookmakers, 5 marchés ; pas de cotes
   historiques pour les autres rencontres.
6. **0 cote manuelle Winamax** : le mécanisme de priorité est testé, mais aucune
   saisie réelle n'est présente.
7. **Fusion non supérieure** : IC du Brier et du Log Loss contient zéro face au
   collectif.
8. **Backtest non relancé après les 40 profils** : la comparaison de référence
   reste antérieure à ce complément.
9. **Cron réseau non exécuté en apply complet** : seuls les dry-runs, `links`,
   les collectes ciblées et les tests de verrou ont été exécutés.
10. **Pas de déploiement** : tout est local, aucune infrastructure hébergée.

### 9.3 Fichiers de preuve

- `reports/matchiq_v3_recovery/math_audit_everton.json`
- `reports/matchiq_v3_recovery/backtest_2026-11-29/summary.json`
- `reports/matchiq_v3_recovery/backtest_2026-11-29/model_ci.json`
- `reports/matchiq_v3_recovery/model_comparison.json`
- `reports/matchiq_v3_recovery/kickoff_profiles_3.3.json`
- `reports/matchiq_v3_recovery/automation-*.json`
- `reports/matchiq_v3_recovery/cron.log`
- `reports/matchiq_v3_recovery/server-3.3.log`

### 9.4 Conclusion

Les absences sont désormais coupées à l'heure exacte de l'analyse, versionnées
et réellement utilisées quand les profils existent. Everton–Liverpool est
recalculable de bout en bout : 26,6574 % de modèle, 20,6402 % sans marge
Pinnacle, +6,017 pt d'edge sans marge, +25,02 % d'EV, avec un plafond de mise
de 5 %. Aucune valeur n'est publiée sans cote fraîche et sans probabilité sans
marge.

La couverture progresse de 5 à 15 rencontres, les 40 liaisons sont confirmées et
les profils sont complétés sans invention. En revanche, la fusion individuelle
n'est pas démontrée supérieure au collectif, et 10 absences restent sans effet
numérique faute de profils. Ces limites sont mesurées, pas masquées.

## 10. Addendum 4.0 — correction de la sensibilité

Le rapport `value_audit_everton_liverpool.json` produit pendant la phase 3.3
utilisait une probabilité de référence de **26,1043 %**, et non 26,6574 %.
La ligne « −3 points / cote 4,54 » donnait donc 4,8935 % ; elle ne répondait
pas à la question posée sur la base auditée. Le script accepte désormais
`--as-of` et le rapport a été régénéré à `2026-11-29T07:45:00+00:00`.

Avec la référence correcte :

```text
(26,6574 % − 3 pt) × 4,54 − 1 = 7,4046 %
```

La formule EV n'était pas fausse ; c'était la référence temporelle qui ne
correspondait pas au rapport mathématique. Détail reproductible :
`reports/matchiq_v4/sensitivity_everton.json`.
