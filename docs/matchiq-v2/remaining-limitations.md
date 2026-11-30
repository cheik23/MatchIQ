# MatchIQ 2.0 — Limites restantes

Document honnête : ce qui n'est pas fait, pas prouvé, ou bloqué par les données.

> **Mise à jour du 28/11/2026.** Le blocage décrit en §1 est **partiellement
> levé** : 7 910 statistiques par match ont été importées du flux public FPL
> (674 joueurs, 20 clubs de Premier League). Les limites qui restent :
>
> | Limite | État |
> |---|---|
> | Statistiques individuelles hors Premier League | **absentes** — Serie A, La Liga, Bundesliga, Ligue 1 restent en `collective_only` |
> | Blessures / absences | **aucune donnée** (`availability_events = 0`) |
> | Compositions officielles | **aucune donnée** (`lineups = 0`) : le XI confirmé n'est jamais utilisé |
> | Cotes historiques | **absentes** : aucun ROI mesuré |
> | Supériorité de la fusion | **non démontrée** (Brier 0,5891 vs 0,5862 sur 20 matchs) |
> | Journal live | 2 matchs réels (12 lignes), 0 réglée au 28/11/2026 |
> | Actualisation | consolidation locale + FPL uniquement ; pas de calendrier distant automatique |
>
> Détail : `finalization-report.md` §10. Le texte ci-dessous décrit l'état
> antérieur à l'import et reste conservé pour mémoire.
>
## 1. Blocage principal : les données joueurs

| Constat | Chiffre |
|---|---|
| Joueurs connus | 2 766 |
| Avec au moins une statistique de match | 137 (4,95 %) |
| Matchs couverts par des stats joueurs | 78 sur 33 403 |
| Joueurs reliés à une équipe | 215 |
| Lignes avec xG | 243 |

Conséquence directe : la fusion joueurs ↔ équipes est **inerte sur données
réelles**. Le backtest donne `fusion ≡ collectif` non pas parce que le câblage
manque (les tests synthétiques prouvent le contraire) mais parce qu'aucun match
évalué ne dispose de 8 joueurs évaluables par équipe.

**Pourquoi ce n'est pas « corrigé » en fabricant des données** : le cahier des
charges l'interdit explicitement, et une fusion alimentée par des minutes ou des
buts inventés produirait des probabilités fausses avec une apparence de sérieux.

**Ce qui est prêt** : schéma (`player_match_stats.observed_at`, `lineups`,
`availability_events`), profils, fenêtres 3/5/10, fiabilité, fusion, tests.
Il ne manque que la matière.

### Plan d'ingestion (sans dépense)

1. **API-Football** (clé déjà présente) : endpoint `fixtures/players` —
   minutes, note, tirs, passes, tacles, cartons par match. Quota gratuit :
   ingérer d'abord les 5 championnats du backtest, saison en cours, par lots de
   20 matchs, avec `observed_at`.
2. **StatsBomb Open Data** (licence ouverte avec attribution) : événements
   détaillés + compositions pour les compétitions couvertes.
3. **FBref** : riche mais conditions d'utilisation restrictives → non
   implémenté, et à ne pas scraper sans accord.
4. **Compositions** : aucune source gratuite fiable dans le projet. Sans elles,
   `start_probability` reste `None` pour la plupart des joueurs, donc la fusion
   reste prudente.

Un adaptateur par fournisseur suffit : `data_sources` déclare la provenance,
`fixture_sources` la correspondance, `observed_at` la fraîcheur.

## 2. Fusion défensive et synergie

- `delta_defence_* = 0`, exposé `unavailable` : le coefficient κ (tacles/duels
  → buts évités) n'est pas identifiable avec 353 lignes.
- `synergy = "not_measured"` : aucune analyse d'association (paires,
  combinaisons) n'est robuste à cette couverture.

## 3. Modèle et validation

- **Pas de cotes historiques** : aucun ROI, aucune comparaison au marché sans
  marge. Le backtest compare au hasard (référence naïve 1/3–1/3–1/3 et
  fréquence de base), pas au bookmaker.
- **ρ (Dixon-Coles)** reste 0 quand une famille a moins de 200 résultats ; sur
  les grands championnats il est estimé mais son gain n'est pas isolé dans les
  métriques présentées.
- **Calibration** : la courbe par tranche existe désormais, mais uniquement
  sur le backtest (`backtest-report.md` §6 : 7 tranches, 1 320 des 1 341
  prédictions entre 30 % et 80 % avec des écarts ≤ 2,5 pt). Aucune prédiction
  live n'étant réglée à ce jour, il n'y a **pas** de courbe de calibration sur
  données live, et les tranches extrêmes (80–100 %) reposent sur 21 matchs.
- **Pas de modèle hiérarchique multi-compétitions** : chaque famille est
  estimée séparément ; une équipe promue n'a pas de prior venant de la division
  inférieure.
- **Pas de marché « mi-temps »** : les données historiques n'ont pas les scores
  à la pause.

## 4. Données et identités

- **Fragmentation de familles** : des libellés régionaux créent deux familles
  pour une même compétition (`argentina primera division` vs
  `amerique du sud argentine`). Les clubs restent séparés par famille ; le
  backtest exclut ces familles faute d'historique. Une table de correspondance
  famille → compétition officielle serait la correction propre.
- **Backfill `fixtures` partiel** : 33 060 lignes insérées, collisions de la clé
  naturelle sur certaines familles. Le moteur ne dépend plus de cette table
  (repli documenté), mais `fixtures` reste incomplète pour l'UI.
- **29 identités en file de revue** : volontairement non fusionnées.
- **1 date sans heure**, exclue des fenêtres strictes.

## 5. Calendrier et actualisation

- La garde `kickoff > now` empêche désormais de prédire un match commencé
  (HTTP 409) et le contexte journalise l'heure d'émission.
- **Aucun worker de rafraîchissement n'a été créé.** Les modules fournisseurs
  existants (`football_data_org_provider`, `strikerapi_*`) et les scripts
  d'import restent la voie d'actualisation ; ils doivent être planifiés
  (cron/Task Scheduler) par l'exploitant. Aucune collecte massive n'est lancée à
  l'ouverture de l'interface.
- Les matchs « reportés/annulés » ne sont pas modélisés explicitement : le champ
  `status` existe dans `fixtures`, mais l'API de prédiction ne s'appuie que sur
  le score et le coup d'envoi.

## 6. Interface

- Le correctif de classement/libellés est appliqué, mais **non vérifié dans un
  navigateur** (pas de test UI, pas de capture).
- Les fiches joueurs/équipes riches (radar, comparaisons, badges d'incertitude)
  ne sont pas construites : l'API expose les données, le frontend n'affiche pas
  encore les nouveaux champs (`mode`, `coverage`, `players`).
- Aucun style ni écran existant n'a été supprimé.

## 7. Tests

- 2 échecs préexistants dans `test_matchiq_virtual_betting.py` (fixtures datées
  du 2026-11-10, devenues passées). Non causés par 2.0, non masqués.
- Pas de tests de charge, pas de tests navigateur, pas de tests PostgreSQL.

## 8. Ce qui serait nécessaire pour aller plus loin

| Priorité | Action | Effet attendu |
|---|---|---|
| 1 | Ingestion API-Football `fixtures/players` sur 5 championnats | fusion réellement active, backtest `full` |
| 2 | Cotes historiques (une source, même partielle) | ROI et comparaison au marché |
| 3 | Correspondance famille → compétition officielle | récupère les familles fragmentées |
| 4 | Compositions probables (source payante ou manuelle) | `start_probability` fiable |
| 5 | Courbe de calibration live (journal réglé) | validation hors backtest |
