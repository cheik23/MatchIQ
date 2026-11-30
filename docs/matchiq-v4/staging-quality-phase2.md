# MatchIQ — phase 2 : qualité, dédoublonnage et rapprochement du staging

**Date :** 30 novembre 2026
**Base de travail :** copie `.tmp/staging_work.sqlite3` (77,8 Mo) du staging `backend/matchiq_sources.sqlite3`
**Base principale :** ouverte **en lecture seule**, jamais écrite
**Aucune migration appliquée, aucun commit, aucun cron ajouté**

---

## 1. Méthode

- Toutes les analyses tournent sur la copie : `scripts/matchiq_sources_quality.py` refuse explicitement de travailler sur le fichier de staging réel.
- Les payloads bruts ne sont jamais modifiés ; aucune ligne du staging n'est supprimée.
- Le score n'est **jamais** un critère d'identité : il ne sert qu'à contrôler un rapprochement déjà établi par les équipes, la date et l'horaire.
- Les sorties sont reproductibles : relancer le script régénère exactement les mêmes rapports.

---

## 2. Volumes exacts recalculés

| Source | Matchs | Avec score | Compétitions | Saisons | Premier / dernier coup d'envoi |
|---|---:|---:|---:|---:|---|
| football_charts | **76 989** | 76 989 | 92 | 7 | 2023-02-17 → 2026-07-05 |
| openligadb | **1 836** | 1 440 | 2 | 3 | 2024-08-02 → 2027-05-23 |
| sportscore | **53** | 7 | 30 | — | 2026-11-30 (journée) |
| **Total** | **78 878** | **78 436** | 124 couples source×compétition | | |

Événements : **212 265** — football_charts 207 765 (buts), openligadb 4 466 (4 167 buts, 230 penalties, 69 CSC), sportscore 34 (10 buts, 14 jaunes, 9 remplacements, 1 rouge).

Autres tables : classements 79, compositions 397, absences 91, cotes **0**, payloads bruts 22 (3 378 657 octets), conflits 18.

Contrôles d'intégrité de la copie : `PRAGMA integrity_check` = `ok`, `PRAGMA foreign_key_check` = 0 violation.

Les 76 989 matchs Football Charts sont bien conservés (`football_charts_intact = true`), avec `source_id`, `external_id`, `collected_at`, `published_at`, `kickoff_utc`, `payload_hash` et `data_status` sur chaque ligne.

---

## 3. Combien de matchs réellement uniques ?

Méthode : regroupement par couple d'équipes normalisées, puis par proximité horaire (fenêtre 12 h, fusion à 24 h pour les reports entre sources). Seuils de classement : **≤ 15 min = certain**, **≤ 180 min = probable**, plusieurs dates dans la fenêtre = **ambigu**.

| Mesure | Valeur |
|---|---:|
| Enregistrements bruts | 78 878 |
| Groupes construits | 78 282 |
| Groupes **certains** (2 sources, même horaire) | **534** |
| Groupes **probables** (écart 60–300 min) | **3** |
| Groupes **ambigus** | **0** |
| Doublons **internes** à un fournisseur | **59** |
| Enregistrements mono-source | 77 686 |
| **Matchs uniques (certains seuls)** | **78 344** |
| Matchs uniques (certains + probables) | 78 341 |
| Matchs uniques (en retirant aussi les doublons internes) | **78 285** |
| Groupes certains avec désaccord de score | **1** |

Le chiffre à retenir pour la suite est **78 285** matchs uniques, ou 78 344 si l'on conservait les 59 doublons internes comme des rencontres distinctes. Aucune fusion n'a été écrite : ce sont des comptages, pas des modifications.

### 3.1 Les 59 doublons internes

Ce ne sont pas des matchs joués deux fois : la même rencontre est listée **deux fois avec deux compétitions différentes**, à la même seconde et avec le même score. Exemples :

| Rencontre | Date | Étiquettes |
|---|---|---|
| Red Star – Rodez | 2026-05-12 | Ligue 1 **et** Ligue 2 |
| Wolfsburg – Paderborn | 2026-05-21 | Bundesliga **et** 2. Bundesliga |
| SC Weiche – Oldenburg | 2025-10-18 | « SC Weiche » **et** « SC Weiche-08 », même Regionalliga |

Cause probable : une étiquette de division erronée dans le jeu de données (équipe promue ou reléguée classée dans les deux divisions). Ces lignes restent en staging, signalées dans `sources_match_links.csv`.

### 3.2 Le seul désaccord de score entre sources

`Hannover – Paderborn`, même coup d'envoi : **0-0** (Football Charts) contre **1-1** (OpenLigaDB). Les deux lignes sont conservées, le groupe est marqué `score_consistent = false` et reste non arbitré. C'est un **19ᵉ conflit**, distinct des 18 conflits avec la base principale.

---

## 4. Audit des événements

| Comparaison (506 rencontres liées avec buts des deux côtés) | Nombre |
|---|---:|
| Minutes strictement identiques | **308** |
| Différence de convention (arrondi, arrêts de jeu 45/90) | **94** |
| Timeline absente dans une source (OpenLigaDB) | **91** |
| Désaccord réel (nombre de buts différent) | **13** |

Aucun événement n'est fusionné ni supprimé : chaque événement garde `source_id`, `external_id`, `event_index`, sa minute d'origine et le payload de sa source. Les 13 désaccords réels sont listés intégralement dans `sources_events_audit.json` ; ils portent sur des buts manquants dans la timeline OpenLigaDB, jamais sur des buts inventés.

---

## 5. Anomalies de minutes (recalculées)

Les 78 incohérences annoncées étaient un comptage partiel limité à Football Charts. Le recalcul sur les 78 436 matchs avec score donne :

| Catégorie | Matchs |
|---|---:|
| Timeline cohérente avec le score | 71 950 |
| 0-0 sans événement | 5 873 |
| Buts sans timeline du tout | 69 |
| Plusieurs buts à la même minute (cas valide) | 173 |
| Nombre d'événements ≠ nombre de buts | **83** |
| Minutes partiellement absentes | 27 |
| Toutes les minutes absentes (OpenLigaDB) | **261** |

Minutes nulles : **897** (toutes OpenLigaDB), minutes invalides (négatives ou > 130) : **0**. Aucune minute n'a été convertie en zéro ni déduite du score.

---

## 6. Les 18 conflits de score

Dossier complet dans `sources_conflicts_dossier.json` : identifiants externes, équipes, compétition, saison, horaires, scores des deux côtés, mi-temps de la source, statut, dates de collecte et empreinte du payload.

| Conclusion | Nombre |
|---|---:|
| Une seule piste étayée | 4 |
| Plusieurs pistes | 0 |
| Aucune preuve suffisante | **14** |
| Résolus | **0** |
| Dont « score principal = mi-temps de la source » | **2** |

Hypothèses testées pour chaque cas : score principal égal à la mi-temps de la source, domicile/extérieur inversés, autre rencontre du même couple portant le score principal (date décalée), compétitions réellement différentes (contrôle, pas une preuve).

Deux cas ressortent : `Bristol Rovers – Bromley` (source 2-3, mi-temps 2-0, base 2-0) et `Leyton Orient – Bradford City` (source 2-1, mi-temps 1-1, base 1-1). La base principale **ne stocke pas la mi-temps**, donc la piste ne peut pas être confirmée : rien n'est arbitré, les 18 conflits restent `unresolved`.

---

## 7. Identifiants d'équipes

1 973 entrées d'équipes observées (Football Charts 1 813, OpenLigaDB 40, SportScore 100, Touchline 20).

| Catégorie | Nombre |
|---|---:|
| Candidats **exacts** entre plusieurs sources (même nom normalisé, même pays) | **37** |
| Candidats **ambigus** (même nom, pays différents) | **5** |
| Candidats **flous** (similarité ≥ 0,88, même pays, même type) | **5** |
| Équipes féminines détectées | 82 |
| Équipes réserves détectées | 112 |
| Équipes de jeunes détectées | 81 |

La normalisation retire accents, ponctuation, tokens de club (`FC`, `VfB`, `AC`…) et préfixes numériques (`1. FC Köln` = `FC Köln`). Les équipes féminines, réserves (`II`, `B`) et jeunes (`U19`, `U21`) sont étiquetées et **exclues** des rapprochements flous : `Lyon W` n'est jamais rapproché de `Lyon`.

Le slug SportScore est utilisé comme identifiant externe ; il est stable dans les données observées (un même club garde le même slug d'une compétition à l'autre), mais aucune garantie contractuelle n'existe : le champ reste `external_id` de source, jamais un identifiant canonique.

Aucune fusion n'est effectuée. Le catalogue complet est dans `sources_team_candidates.csv` (1 973 lignes + en-tête).

---

## 8. Les 397 lignes Touchline Wire

Ce sont **397 joueurs uniques** (aucun doublon), répartis en **20 clubs** :

- **220 titulaires** (11 × 20) ;
- **177 remplaçants** ;
- 20 lignes par club pour 18 clubs, 19 pour `fulham` et `sunderland` (banc incomplet de 8) ;
- **0 lien avec un fixture** : la source publie un XI prévisionnel courant, pas une composition par match ;
- `is_predicted = 1` et `is_official = 0` sur **100 %** des lignes.

Contradictions internes détectées : **3 joueurs** (ids 119, 211, 223) figurent à la fois dans un XI prédit et dans la liste des absents. Aucune correction n'est appliquée : les deux observations restent visibles.

Les 91 absences se répartissent ainsi : 68 blessés (0 % de chance de jouer), 13 incertains à 75 %, 2 incertains à 50 %, 7 suspendus, 1 inéligible. Le champ `expected_return` et `news` sont conservés tels quels, sans reconstruction rétroactive.

---

## 9. Pourquoi AU Odds renvoie zéro cote

Trois requêtes au total (2 en phase 1, 2 ciblées en phase 2, quota 96 → 94 restants) : toutes en HTTP 200, `tier: free`, `market_scope: main`, `count: 0`, `freshness_seconds: null`.

- sans filtre, puis `sport_key=soccer_epl`, puis `sport_key=basketball_nba` : **count = 0** dans les trois cas ;
- les paramètres respectent les bornes documentées (un hors-borne renvoie 422) ;
- aucune clé n'est requise pour le niveau gratuit, et le tier est bien `free` ;
- la documentation ne publie **aucun endpoint de couverture** et précise « capture cycle : scan timing varies ».

Causes éliminées : quota épuisé, paramètre invalide, marché hors périmètre (403), clé manquante, filtre trop restrictif, panne réseau. Explication retenue : **le magasin de cotes du fournisseur était vide au moment des requêtes**, pas un problème de requête. Statuts conservés : joignable = vrai, données disponibles = faux, couverture = inconnue, erreur d'accès = faux. Aucune cote n'a été inventée.

---

## 10. Fiabilité des 22 payloads bruts

| Contrôle | Résultat |
|---|---|
| Payloads archivés | 22 (3 378 657 octets) |
| Hash SHA-256 recalculé ≠ hash stocké | **0** |
| Payloads réduits à un marqueur de taille | **1** (Football Charts) |
| Hashs dupliqués (même réponse rejouée) | 3 (classements SportScore demandés deux fois) |

**Limite corrigée :** le CSV Football Charts n'était archivé que sous la forme `[texte 9800279 octets]`. Le fichier original a été conservé **sans nouveau téléchargement** dans `backend/datasets/football_charts/football_charts_matches_2026.10.csv` avec :

- taille 9 800 279 octets ;
- SHA-256 `08d1a0863d703550fe6e7fb1ef9faed4ea3cea95c664012373b1a1e1f159be10` ;
- licence CC BY 4.0, attribution et DOI dans `ATTRIBUTION.md` ;
- 76 991 lignes, dont **76 989 clés uniques** : 2 clés dupliquées, dont une avec deux scores contradictoires (`Werder Bremen II – Hamburger SV II`, 1:1 et 2:1). L'import a conservé la dernière ligne ; l'autre reste lisible dans l'archive.

Les 21 autres payloads contiennent le corps complet de la réponse et permettent de rejouer la normalisation sans rappeler le fournisseur.

---

## 11. Proposition de rapprochement canonique

Rien n'est appliqué. Ce qui est prêt pour revue humaine :

| Fichier | Contenu |
|---|---|
| `reports/matchiq_v4/sources_match_links.csv` | 596 groupes : 534 certains, 3 probables, 59 doublons internes, avec identifiants externes, horaires, compétitions et scores |
| `reports/matchiq_v4/sources_team_candidates.csv` | 1 973 équipes, candidats exacts/ambigus/flous et niveau de confiance |
| `reports/matchiq_v4/sources_canonical_proposal.json` | synthèse et étapes de revue |
| `docs/matchiq-v4/migration-proposal-canonical-links.sql` | 3 tables + 1 vue additives (`matchiq_match_link_groups`, `matchiq_match_links`, `matchiq_team_link_candidates`), statut de revue par groupe, **non appliquée** |

Chaque lien conserve tous les identifiants externes et la provenance ; un enregistrement non rattaché reste visible.

---

## 12. Tests

Nouveau fichier `backend/tests/test_sources_quality.py` : **21 tests**, sans réseau.

Couverts : normalisation des noms (accents, tokens de club, préfixes numériques), indicateurs féminine/réserve/jeunes, seuils certain/probable/ambigu, doublon interne, score non utilisé comme identité, arithmétique des comptages, classification des événements (identique, convention, timeline absente, désaccord), minutes jamais inventées, dossier de conflit (piste mi-temps, contrôle de compétition qui ne fabrique pas de preuve), refus de fusionner `Lyon W` avec `Lyon`, compositions Touchline toujours prédites, détection de hash invalide et de marqueur, **aucune écriture dans le staging pendant l'analyse**, refus du script de travailler sur le staging réel.

---

## 13. Limites restantes

1. Les 59 doublons internes et le conflit `Hannover – Paderborn` ne peuvent pas être tranchés sans une troisième source indépendante.
2. Les 18 conflits restent ouverts : la base principale ne conserve ni mi-temps ni provenance détaillée, ce qui empêche de conclure.
3. 91 rencontres liées n'ont aucune timeline côté OpenLigaDB : les événements ne peuvent pas être comparés.
4. Les 5 candidats d'équipes « flous » et les 5 « ambigus » exigent une revue humaine ; aucun n'est appliqué.
5. La couverture AU Odds reste inconnue : aucune cote observée, aucune preuve d'existence.
6. Le rapprochement s'appuie sur des noms normalisés, pas sur des identifiants : deux clubs homonymes de divisions différentes resteraient indistinguables sans contrôle humain.
7. Aucun test de charge : les analyses tournent en 11 s sur 78 878 lignes.

---

## 14. État du dépôt

- Branche `main`, HEAD `6f4b1f0`, aucun commit, aucun push.
- `backend/matchiq.sqlite3` : non modifiée (lecture seule), `integrity ok`, `foreign_key_check` 0.
- `backend/matchiq_sources.sqlite3` : **non modifiée** ; tout le travail s'est fait sur `.tmp/staging_work.sqlite3`.
- Aucun cron ajouté, aucun modèle touché, aucun paramètre de mise modifié.
