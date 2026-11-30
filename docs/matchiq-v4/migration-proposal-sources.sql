-- Proposition de migration additive — NON APPLIQUÉE.
-- Objectif : rendre les données du staging `backend/matchiq_sources.sqlite3`
-- interrogeables depuis la base principale sans écraser aucune observation
-- existante. Aucune instruction destructive, aucune réécriture de score.
--
-- À exécuter uniquement après autorisation explicite, sur une sauvegarde
-- vérifiée de `backend/matchiq.sqlite3` (voir docs/matchiq-v4/final-closure-4.0.md).

BEGIN;

-- 1. Registre des sources : une ligne par fournisseur, licence et attribution.
CREATE TABLE IF NOT EXISTS matchiq_data_sources (
    source_id            TEXT PRIMARY KEY,
    display_name         TEXT NOT NULL,
    base_url             TEXT,
    licence              TEXT,
    attribution          TEXT,
    tier                 TEXT,
    daily_quota          INTEGER,
    enabled              INTEGER NOT NULL DEFAULT 1,
    notes                TEXT
);

-- 2. Matchs normalisés par source (aucune fusion automatique avec `matches`).
CREATE TABLE IF NOT EXISTS matchiq_source_matches (
    source_id            TEXT NOT NULL,
    external_id          TEXT NOT NULL,
    competition_external TEXT,
    competition          TEXT,
    country              TEXT,
    season               TEXT,
    kickoff_utc          TEXT,
    home_team            TEXT,
    away_team            TEXT,
    home_goals           INTEGER,
    away_goals           INTEGER,
    home_ht              INTEGER,
    away_ht              INTEGER,
    status               TEXT,
    published_at         TEXT,
    collected_at         TEXT NOT NULL,
    payload_hash         TEXT NOT NULL,
    data_status          TEXT NOT NULL DEFAULT 'available',
    canonical_match_id   TEXT,          -- rempli uniquement par un rapprochement explicite
    PRIMARY KEY (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_msm_kickoff ON matchiq_source_matches(kickoff_utc);
CREATE INDEX IF NOT EXISTS idx_msm_canonical ON matchiq_source_matches(canonical_match_id);

-- 3. Événements de match (buts horodatés, cartons si la source les publie).
CREATE TABLE IF NOT EXISTS matchiq_source_match_events (
    source_id     TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    event_index   INTEGER NOT NULL,
    minute        INTEGER,
    event_type    TEXT,
    team          TEXT,
    player        TEXT,
    assist        TEXT,
    detail        TEXT,
    collected_at  TEXT NOT NULL,
    PRIMARY KEY (source_id, external_id, event_index)
);

-- 4. Classements par source et par saison.
CREATE TABLE IF NOT EXISTS matchiq_source_standings (
    source_id            TEXT NOT NULL,
    competition_external TEXT NOT NULL,
    season               TEXT NOT NULL,
    team_external        TEXT,
    team_name            TEXT NOT NULL,
    rank                 INTEGER,
    played               INTEGER,
    won                  INTEGER,
    drawn                INTEGER,
    lost                 INTEGER,
    goals_for            INTEGER,
    goals_against        INTEGER,
    points               INTEGER,
    form                 TEXT,
    collected_at         TEXT NOT NULL,
    PRIMARY KEY (source_id, competition_external, season, team_name)
);

-- 5. Compositions : `is_official=0` par défaut, une composition prédite n'est
--    jamais promue officielle sans preuve explicite.
CREATE TABLE IF NOT EXISTS matchiq_source_lineups (
    source_id        TEXT NOT NULL,
    club_external    TEXT NOT NULL,
    fixture_external TEXT,
    player_external  TEXT NOT NULL,
    player_name      TEXT,
    position         TEXT,
    is_starter       INTEGER,
    formation        TEXT,
    is_predicted     INTEGER NOT NULL DEFAULT 0,
    is_official      INTEGER NOT NULL DEFAULT 0,
    confidence       REAL,
    status           TEXT,
    published_at     TEXT,
    collected_at     TEXT NOT NULL,
    PRIMARY KEY (source_id, club_external, player_external, fixture_external)
);

-- 6. Absences et disponibilités (jamais reconstruites rétroactivement).
CREATE TABLE IF NOT EXISTS matchiq_source_availability (
    source_id         TEXT NOT NULL,
    player_external   TEXT NOT NULL,
    player_name       TEXT,
    club_external     TEXT,
    status            TEXT,
    chance_of_playing INTEGER,
    category          TEXT,
    expected_return   TEXT,
    news              TEXT,
    published_at      TEXT,
    collected_at      TEXT NOT NULL,
    PRIMARY KEY (source_id, player_external)
);

-- 7. Cotes : la provenance et la fraîcheur sont des colonnes, pas des métadonnées.
CREATE TABLE IF NOT EXISTS matchiq_source_odds_quotes (
    source_id         TEXT NOT NULL,
    event_external    TEXT NOT NULL,
    bookmaker         TEXT NOT NULL,
    market            TEXT NOT NULL,
    selection         TEXT NOT NULL,
    line              REAL,
    decimal_odds      REAL NOT NULL,
    captured_at       TEXT,
    freshness_seconds INTEGER,
    devigged_p        REAL,
    home_team         TEXT,
    away_team         TEXT,
    commence_time     TEXT,
    collected_at      TEXT NOT NULL,
    PRIMARY KEY (source_id, event_external, bookmaker, market, selection, line, captured_at)
);

-- 8. Conflits entre sources : jamais résolus automatiquement.
CREATE TABLE IF NOT EXISTS matchiq_source_conflicts (
    source_id          TEXT NOT NULL,
    source_external_id TEXT NOT NULL,
    home_team          TEXT,
    away_team          TEXT,
    kickoff_utc        TEXT,
    source_home_goals  INTEGER,
    source_away_goals  INTEGER,
    main_home_goals    INTEGER,
    main_away_goals    INTEGER,
    main_competition   TEXT,
    detected_at        TEXT NOT NULL,
    resolution         TEXT NOT NULL DEFAULT 'unresolved',
    PRIMARY KEY (source_id, source_external_id)
);

-- 9. Vue de lecture : uniquement les matchs rattachés explicitement, pour que
--    rien n'entre dans les modèles par simple copie de table.
CREATE VIEW IF NOT EXISTS v_matchiq_matches_enrichis AS
SELECT m.id AS canonical_match_id,
       s.source_id,
       s.external_id,
       s.home_goals,
       s.away_goals,
       s.home_ht,
       s.away_ht,
       s.kickoff_utc,
       s.collected_at,
       s.data_status
FROM matchiq_source_matches s
JOIN matches m ON m.id = s.canonical_match_id
WHERE s.canonical_match_id IS NOT NULL
  AND s.data_status IN ('available', 'official');

COMMIT;

-- Rappel : aucune écriture dans `historical_matches`, `matches` ou `predictions`.
-- Le rattachement (`canonical_match_id`) reste une opération manuelle et auditée.
