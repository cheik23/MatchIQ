-- Schéma PostgreSQL cible pour l'évolution de MatchIQ.
-- La v1 exécute SQLite localement ; ce fichier n'est pas appliqué automatiquement.
CREATE TABLE competitions (
  id BIGSERIAL PRIMARY KEY,
  provider TEXT NOT NULL,
  provider_competition_id TEXT,
  name TEXT NOT NULL,
  country TEXT,
  UNIQUE(provider, provider_competition_id)
);

CREATE TABLE teams (
  id BIGSERIAL PRIMARY KEY,
  provider TEXT NOT NULL,
  provider_team_id TEXT,
  name TEXT NOT NULL,
  country TEXT,
  UNIQUE(provider, provider_team_id)
);

CREATE TABLE matches (
  id BIGSERIAL PRIMARY KEY,
  provider TEXT NOT NULL,
  provider_match_id TEXT,
  competition_id BIGINT REFERENCES competitions(id),
  season TEXT,
  home_team_id BIGINT NOT NULL REFERENCES teams(id),
  away_team_id BIGINT NOT NULL REFERENCES teams(id),
  kickoff TIMESTAMPTZ NOT NULL,
  status TEXT NOT NULL DEFAULT 'scheduled',
  home_score SMALLINT,
  away_score SMALLINT,
  source_updated_at TIMESTAMPTZ,
  ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE(provider, provider_match_id),
  CHECK (home_team_id <> away_team_id)
);

CREATE TABLE match_statistics (
  id BIGSERIAL PRIMARY KEY,
  match_id BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  team_id BIGINT NOT NULL REFERENCES teams(id),
  metric TEXT NOT NULL,
  value NUMERIC NOT NULL,
  provider TEXT NOT NULL,
  source_updated_at TIMESTAMPTZ,
  UNIQUE(match_id, team_id, metric, provider)
);

CREATE TABLE odds_snapshots (
  id BIGSERIAL PRIMARY KEY,
  match_id BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  provider TEXT NOT NULL,
  bookmaker TEXT NOT NULL,
  market TEXT NOT NULL,
  selection TEXT NOT NULL,
  decimal_odds NUMERIC(10,4) NOT NULL CHECK (decimal_odds > 1),
  captured_at TIMESTAMPTZ NOT NULL,
  UNIQUE(match_id, provider, bookmaker, market, selection, captured_at)
);

CREATE TABLE predictions (
  id BIGSERIAL PRIMARY KEY,
  match_id BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  model_name TEXT NOT NULL,
  model_version TEXT NOT NULL,
  market TEXT NOT NULL,
  selection TEXT NOT NULL,
  probability NUMERIC(8,7) NOT NULL CHECK (probability BETWEEN 0 AND 1),
  generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  inputs_cutoff_at TIMESTAMPTZ NOT NULL,
  model_parameters JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE model_runs (
  id BIGSERIAL PRIMARY KEY,
  model_name TEXT NOT NULL,
  model_version TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,
  dataset_description TEXT NOT NULL,
  metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
  status TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE alerts (
  id BIGSERIAL PRIMARY KEY,
  match_id BIGINT REFERENCES matches(id) ON DELETE CASCADE,
  alert_type TEXT NOT NULL,
  condition_json JSONB NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_matches_kickoff ON matches(kickoff);
CREATE INDEX idx_odds_match_captured ON odds_snapshots(match_id, captured_at DESC);
CREATE INDEX idx_predictions_match_generated ON predictions(match_id, generated_at DESC);
