# MatchIQ 4.0 — extension et fiabilisation de la collecte des données football

**Date :** 30 novembre 2026
**Périmètre :** ajout de sources gratuites, stockage avec provenance, contrôles qualité. Aucune migration de la base principale, aucun changement de modèle, aucun commit.

---

## 1. Ce qui existait avant la campagne

Base principale `backend/matchiq.sqlite3` : 545,6 Mo, `integrity_check ok`, 0 violation de clé étrangère, 61 tables.

| Donnée | Volume |
|---|---:|
| `matches` | 4 433 |
| `historical_matches` | 31 885 |
| `fixtures` / `fixture_sources` | 33 060 / 33 060 |
| `competitions` / `teams` / `players` | 513 / 6 560 / 2 770 |
| `player_match_stats` | 8 020 |
| `lineups` | **0** |
| `availability_events` | 18 |
| `matchiq_odds_snapshots` | 2 518 (20 rencontres, 9 books) |
| `predictions` live / backtest | 78 / 14 916 |

Connecteurs opérationnels conservés tels quels : OpenLigaDB, API-Football (quota local 20/j), API-Football odds (8/j), football-data.org, ESPN, StatsBomb, KickoffAPI. Match en Direct reste désactivé.

**Manques confirmés :** aucune composition officielle, quasi aucune absence, cotes trop rares pour un CLV, historique joueurs limité, un seul référentiel de résultats.

---

## 2. Choix d'outils (dépôts GitHub)

| Outil | Décision | Justification |
|---|---|---|
| **Scrapling** | non installé | PyPI sert 0.5.1 (la 0.5.2 n'y est pas publiée à cette date). Le paquet de base ne contient que le parseur ; les fetchers exigent `[fetchers]` (curl_cffi, playwright, patchright, Chromium). Toutes les sources retenues exposent du JSON : `httpx` suffit. Ses fonctions anti-bot/CAPTCHA/proxy sont interdites ici. |
| **CLI-Anything** | non installé | Générateur de CLI à installation globale (plugins Pi/Cursor/OpenCode) et publication de paquets. Le besoin local est couvert par une CLI maison en lecture seule, sans dépendance nouvelle. |
| **public-apis / public-api-lists** | consultés comme catalogues | Aucun code importé, aucune dépendance. |

CLI maison livrée : `python -m backend.app.sources.cli` → `audit`, `coverage`, `probe`, `collect`, `conflicts`, `report`.

---

## 3. Architecture de collecte

Séparation stricte en 6 étapes, matérialisée par le code :

1. **collecte brute** → `SourceClient` (User-Agent identifiable, intervalle minimal, quota vérifié *avant* le réseau, backoff, arrêt sur 401/403/429) ;
2. **archive brute** → `source_raw_payloads` (corps complet + SHA-256 + octets) ;
3. **normalisation** → adaptateur dédié par source ;
4. **provenance** → `source_id`, `external_id`, `collected_at`, `published_at`, `kickoff_utc`, `payload_hash`, `data_status` ;
5. **contrôle qualité** → doublons, champs manquants, cohérence des scores, conflits avec la base principale ;
6. **couverture** → `coverage()` et rapport `sources_coverage.json`.

Le staging est un fichier séparé : `backend/matchiq_sources.sqlite3` (77,8 Mo). **Aucune table de la base principale n'a été créée, modifiée ou alimentée.**

Statuts de donnée explicites : `available`, `not_available`, `not_covered`, `not_collected`, `stale`, `estimated`, `predicted`, `official`.

---

## 4. Sources testées et résultats réels

### 4.1 Football Charts (Zenodo, CC BY 4.0) — le gain principal

`football_charts_matches.csv`, 9,8 Mo, DOI 10.5281/zenodo.23348754, publication 2026-10-13.

| Mesure | Valeur |
|---|---:|
| Matchs importés | **76 989** |
| Ligues (codes) | **92** |
| Pays | 42 |
| Saisons | 7 libellés (2023 → 2026) |
| Matchs avec score | 76 989 (100 %) |
| Minutes de but importées | **207 765** |
| Doublons | 0 |
| Coup d'envoi manquant | 0 |
| Coup d'envoi postérieur à la publication | 0 |

Limites : pas de buteur, pas de composition, pas de cote, pas d'identifiant d'équipe. Les minutes sont stockées comme événements `goal` avec `team`/`player` à `NULL` — aucune attribution déduite. 78 matchs ont un nombre de minutes de but différent du score total (incohérence de la source, conservée telle quelle) ; 13 matchs dépassent 10 buts (plausible en divisions inférieures et football féminin, non corrigé).

### 4.2 OpenLigaDB (ODbL 1.0)

| Mesure | Valeur |
|---|---:|
| Matchs (bl1+bl2, saisons 2024/2025/2026) | **1 836** |
| Matchs terminés | 1 440 |
| Événements (buts, penalties, CSC) | **4 466** |
| Requêtes | 6 |

Champs disponibles : identifiant, date UTC, journée, équipes, score final, mi-temps, buts horodatés, `lastUpdateDateTime`. Absents : compositions, cartons, statistiques, arbitre. 897 buts n'ont pas de minute fournie (NULL, jamais inventée).

### 4.3 SportScore (sans clé, ~10 000 req/24 h, attribution obligatoire)

| Mesure | Valeur |
|---|---:|
| Matchs collectés | 53 (30 compétitions) |
| Matchs avec score | 7 |
| Incidents/événements | 34 |
| Classements | 59 lignes (Aruba, Indian Super League, Champions League) |
| Requêtes | 10 |

Limites observées : la liste ne fournit pas d'identifiant de match (seul le slug d'URL) ; le détail expose `id`, `incidents`, `stats`, `lineups` mais reste vide pour les matchs non indexés ; le slug `premier-league` renvoie 404 alors que d'autres compétitions fonctionnent.

### 4.4 Touchline Wire (sans clé, attribution)

| Mesure | Valeur |
|---|---:|
| Classement Premier League | 20 clubs |
| Clubs avec XI prédit | 20 |
| Joueurs (titulaires + banc) | **397** |
| Absences/disponibilités | **91** (68 blessés, 16 incertains, 7 suspendus) |
| Requêtes | 3 |

**Toutes les compositions sont marquées `is_predicted=1`, `is_official=0`.** La confiance du fournisseur est conservée telle quelle ; la note « 82,7 % » est une déclaration du fournisseur, non vérifiée ici. Aucune donnée Touchline n'entre dans un modèle.

### 4.5 AU Odds (sans clé, 100 req/jour)

2 requêtes, quota restant 96/100, tier `free`, `market_scope=main` — **0 cote reçue** aux deux passages (`count: 0`) : aucun prix disponible à l'instant de collecte. La source est fonctionnelle et son adaptateur testé, mais **aucun historique de cotes n'a été obtenu**. Rien n'a été simulé.

### 4.6 OpenFoot API

Aucun compte, aucune clé, aucun appel. Documentée comme option future (Starter 5 000 req/mois, sans compositions ni xG).

---

## 5. Totaux réellement collectés

| Source | Matchs | Avec score | Événements | Classements | Compositions | Absences | Cotes |
|---|---:|---:|---:|---:|---:|---:|---:|
| football_charts | 76 989 | 76 989 | 207 765 | 0 | 0 | 0 | 0 |
| openligadb | 1 836 | 1 440 | 4 466 | 0 | 0 | 0 | 0 |
| sportscore | 53 | 7 | 34 | 59 | 0 | 0 | 0 |
| touchlinewire | 0 | 0 | 0 | 20 | 397 | 91 | 0 |
| au_odds | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| **Total** | **78 878** | **78 436** | **212 265** | **79** | **397** | **91** | **0** |

Payloads bruts archivés : 22 (3,38 Mo). Exécutions journalisées : 22, toutes `ok`, 22 requêtes réseau au total.

---

## 6. Qualité et provenance

| Contrôle | Résultat |
|---|---|
| Doublons `(source_id, external_id)` | 0 |
| Lignes sans coup d'envoi | 0 |
| Lignes sans équipes | 0 |
| Scores manquants | 442 (matchs à venir, `not_available`) |
| Événements sans minute | 897 (tous OpenLigaDB, NULL assumé) |
| Conflits avec la base principale | **18** sur 4 061 matchs rapprochés (4 043 identiques) |
| Résolution des conflits | `unresolved`, aucun écrasement |
| Composition prédite marquée officielle | 0 |

Les 18 conflits sont tous des scores différents sur un même couple d'équipes à la même date (League One/Two, Primeira Liga). Ils sont journalisés dans `source_conflicts` avec les deux versions et restent à arbitrer : aucune source n'a été déclarée « vérité ».

**Fuites temporelles :** trois temps sont conservés (`kickoff_utc`, `published_at`, `collected_at`). Le jeu Football Charts est entièrement antérieur à sa publication. En revanche OpenLigaDB et SportScore n'exposent que l'état courant : leur `published_at` est une heure de dernière mise à jour, donc leurs lignes **ne peuvent pas** servir de preuve as-of rétrospective sans instantanés successifs. C'est écrit dans le code et dans les rapports.

---

## 7. Ce qui n'a pas été fait (volontairement)

- Aucune migration de `backend/matchiq.sqlite3` : la proposition additive est dans `docs/matchiq-v4/migration-proposal-sources.sql`, **non appliquée**.
- Aucun modèle modifié (Elo, Dixon-Coles, calibration, ensemble, Kelly intacts). Aucune nouvelle variable injectée.
- Aucune tâche cron ajoutée : la collecte reste manuelle et `--dry-run` possible, conformément à la consigne de ne pas automatiser avant validation.
- Aucune collecte MatchEnDirect, Flashscore, FBref, WhoScored.
- Aucune clé, aucun compte, aucun paiement.
- Aucun score, buteur, blessure ou cote inventé.

---

## 8. Tests

`backend/tests/test_sources_collect.py` : **21 tests**, sans réseau (fixtures de réponses réelles enregistrées).

Couverts : parsing des 5 sources, statuts de match, score live non traité comme résultat, `ht` absent laissé NULL, identifiant stable, rejet d'une cote ≤ 1, structure réelle des classements SportScore, compositions prédites jamais officielles, idempotence des upserts, remplacement (non duplication) des événements, quota vérifié avant réseau, 429 non contourné (une seule tentative), archivage SHA-256, couverture réelle, vocabulaire des statuts, journalisation d'échec.

Suite complète : **690 tests passés**, 1 avertissement, 26,34 s. `compileall` : exit 0. `git diff --check` : propre.

---

## 9. Prochaines étapes, par priorité

1. **Arbitrer les 18 conflits** de score avec une troisième source, puis marquer leur résolution (haute).
2. **Appliquer la migration additive** (après sauvegarde et autorisation) pour rendre les 78 878 matchs interrogeables depuis la base principale via `canonical_match_id` (haute).
3. **Rapprocher les identifiants d'équipes** (alias + identifiants externes) pour le jeu Football Charts, sans fusion automatique (haute).
4. **Mesurer l'apport réel** de l'historique étendu sur le backtest strict, Elo restant la référence (haute) — aucune injection avant cette mesure.
5. **Collecter AU Odds** de façon répétée sur plusieurs jours pour obtenir enfin des cotes exploitables (100 req/jour suffisent), puis évaluer CLV (moyenne).
6. **Ajouter les saisons OpenLigaDB antérieures** (2022-2023) et les autres ligues disponibles (moyenne).
7. **Trouver les slugs SportScore** des grandes compétitions pour étendre les classements (moyenne).
8. **Planifier** `prospective`-like une collecte quotidienne des sources JSON une fois l'arbitrage qualité fait (basse).
9. **Envisager une clé gratuite** Football Charts (200 req/jour) ou OpenFoot Starter si un compte personnel est souhaité (basse, hors campagne).
