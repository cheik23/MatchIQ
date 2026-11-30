-- Proposition additive — liens canoniques issus de la phase 2. NON APPLIQUÉE.
-- Objectif : conserver, sans rien fusionner dans les tables de faits, les
-- correspondances entre les 78 878 enregistrements du staging, avec leur
-- niveau de confiance et leur état de revue humaine.
--
-- À exécuter seulement après sauvegarde et autorisation explicite.

BEGIN;

-- 1. Groupes de rencontres : une ligne par groupe issu du rapprochement.
--    `canonical_key` = équipes normalisées + date UTC du groupe.
CREATE TABLE IF NOT EXISTS matchiq_match_link_groups (
    canonical_key      TEXT PRIMARY KEY,
    confidence         TEXT NOT NULL CHECK (confidence IN ('confident', 'probable', 'ambiguous')),
    date_utc           TEXT,
    kickoff_spread_minutes REAL,
    sources            TEXT NOT NULL,              -- "football_charts+openligadb"
    score_consistent   INTEGER,
    review_status      TEXT NOT NULL DEFAULT 'pending'
                       CHECK (review_status IN ('pending', 'accepted', 'rejected')),
    reviewed_by        TEXT,
    reviewed_at        TEXT,
    created_at         TEXT NOT NULL
);

-- 2. Rattachement de chaque enregistrement source à un groupe.
--    Aucune suppression : un enregistrement non rattaché reste visible.
CREATE TABLE IF NOT EXISTS matchiq_match_links (
    group_key     TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    score_home    INTEGER,
    score_away    INTEGER,
    kickoff_utc   TEXT,
    competition   TEXT,
    season        TEXT,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (group_key, source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_links_source ON matchiq_match_links(source_id, external_id);

-- 3. Candidats de rapprochement d'équipes (jamais appliqués automatiquement).
CREATE TABLE IF NOT EXISTS matchiq_team_link_candidates (
    candidate_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    left_source    TEXT NOT NULL,
    left_name      TEXT NOT NULL,
    left_normalized TEXT NOT NULL,
    right_source   TEXT NOT NULL,
    right_name     TEXT NOT NULL,
    right_normalized TEXT NOT NULL,
    country        TEXT,
    ratio          REAL,
    confidence     TEXT NOT NULL CHECK (confidence IN ('exact', 'medium', 'low', 'ambiguous')),
    review_status  TEXT NOT NULL DEFAULT 'pending'
                   CHECK (review_status IN ('pending', 'accepted', 'rejected')),
    reason         TEXT,
    created_at     TEXT NOT NULL
);

-- 4. Vue de contrôle : nombre d'enregistrements par groupe et par confiance.
CREATE VIEW IF NOT EXISTS v_matchiq_link_summary AS
SELECT g.confidence,
       COUNT(DISTINCT g.canonical_key) AS groups,
       COUNT(l.external_id) AS records,
       SUM(CASE WHEN g.review_status = 'accepted' THEN 1 ELSE 0 END) AS accepted_groups
FROM matchiq_match_link_groups g
LEFT JOIN matchiq_match_links l ON l.group_key = g.canonical_key
GROUP BY g.confidence;

COMMIT;

-- Aucune écriture dans `matches`, `historical_matches`, `predictions` ou `fixtures`.
-- Les groupes 'probable' et 'ambiguous' restent à revue humaine avant tout usage.
