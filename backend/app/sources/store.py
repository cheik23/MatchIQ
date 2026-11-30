"""Magasin de staging avec provenance pour la collecte football.

Chaque ligne conserve sa source, son identifiant externe, la date de collecte,
la date de publication (si le fournisseur la fournit), l'empreinte du payload
brut et un statut de donnée explicite. Les payloads bruts sont conservés pour
permettre de rejouer une normalisation sans rappeler le fournisseur.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_SOURCE_DB = Path("backend/matchiq_sources.sqlite3")

DATA_STATUSES = (
    "available",            # fournie par la source et complète
    "not_available",        # la source ne fournit pas l'information
    "not_covered",          # compétition/équipe hors couverture du fournisseur
    "not_collected",        # collectable mais pas encore collecté
    "stale",                # trop ancienne pour être utilisée
    "estimated",            # calculée par MatchIQ (jamais un fait source)
    "predicted",            # prédite par le fournisseur (jamais officielle)
    "official",             # confirmée officiellement
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_registry (
    source_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    base_url TEXT,
    licence TEXT,
    attribution TEXT,
    tier TEXT,
    daily_quota INTEGER,
    min_interval_seconds REAL DEFAULT 1.0,
    enabled INTEGER NOT NULL DEFAULT 1,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS source_runs (
    run_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    endpoint TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS source_raw_payloads (
    payload_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    params TEXT,
    fetched_at TEXT NOT NULL,
    http_status INTEGER,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_source ON source_raw_payloads(source_id, fetched_at);

CREATE TABLE IF NOT EXISTS source_matches (
    source_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    competition_external TEXT,
    competition TEXT,
    country TEXT,
    season TEXT,
    kickoff_utc TEXT,
    home_team TEXT,
    away_team TEXT,
    home_goals INTEGER,
    away_goals INTEGER,
    home_ht INTEGER,
    away_ht INTEGER,
    status TEXT,
    venue TEXT,
    referee TEXT,
    published_at TEXT,
    collected_at TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    data_status TEXT NOT NULL DEFAULT 'available',
    PRIMARY KEY (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_matches_kickoff ON source_matches(kickoff_utc);
CREATE INDEX IF NOT EXISTS idx_matches_teams ON source_matches(home_team, away_team);

CREATE TABLE IF NOT EXISTS source_match_events (
    source_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    event_index INTEGER NOT NULL,
    minute INTEGER,
    event_type TEXT,
    team TEXT,
    player TEXT,
    assist TEXT,
    detail TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (source_id, external_id, event_index)
);

CREATE TABLE IF NOT EXISTS source_standings (
    source_id TEXT NOT NULL,
    competition_external TEXT NOT NULL,
    season TEXT NOT NULL,
    team_external TEXT,
    team_name TEXT NOT NULL,
    rank INTEGER,
    played INTEGER,
    won INTEGER,
    drawn INTEGER,
    lost INTEGER,
    goals_for INTEGER,
    goals_against INTEGER,
    points INTEGER,
    form TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (source_id, competition_external, season, team_name)
);

CREATE TABLE IF NOT EXISTS source_lineups (
    source_id TEXT NOT NULL,
    club_external TEXT NOT NULL,
    fixture_external TEXT,
    player_external TEXT NOT NULL,
    player_name TEXT,
    position TEXT,
    is_starter INTEGER,
    formation TEXT,
    is_predicted INTEGER NOT NULL DEFAULT 0,
    is_official INTEGER NOT NULL DEFAULT 0,
    confidence REAL,
    status TEXT,
    published_at TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (source_id, club_external, player_external, fixture_external)
);

CREATE TABLE IF NOT EXISTS source_availability (
    source_id TEXT NOT NULL,
    player_external TEXT NOT NULL,
    player_name TEXT,
    club_external TEXT,
    status TEXT,
    chance_of_playing INTEGER,
    category TEXT,
    expected_return TEXT,
    news TEXT,
    published_at TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (source_id, player_external)
);

CREATE TABLE IF NOT EXISTS source_odds_quotes (
    source_id TEXT NOT NULL,
    event_external TEXT NOT NULL,
    bookmaker TEXT NOT NULL,
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    decimal_odds REAL NOT NULL,
    captured_at TEXT,
    freshness_seconds INTEGER,
    devigged_p REAL,
    home_team TEXT,
    away_team TEXT,
    commence_time TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (source_id, event_external, bookmaker, market, selection, line, captured_at)
);
CREATE INDEX IF NOT EXISTS idx_quotes_event ON source_odds_quotes(event_external);

CREATE TABLE IF NOT EXISTS source_conflicts (
    source_id TEXT NOT NULL,
    source_external_id TEXT NOT NULL,
    home_team TEXT,
    away_team TEXT,
    kickoff_utc TEXT,
    source_home_goals INTEGER,
    source_away_goals INTEGER,
    main_home_goals INTEGER,
    main_away_goals INTEGER,
    main_competition TEXT,
    detected_at TEXT NOT NULL,
    resolution TEXT NOT NULL DEFAULT 'unresolved',
    PRIMARY KEY (source_id, source_external_id)
);
"""


class SourceError(RuntimeError):
    """Erreur de collecte, de quota ou de réponse fournisseur."""


class QuotaExceeded(SourceError):
    """Le quota journalier local de la source est épuisé."""


class SourceBlocked(SourceError):
    """Le fournisseur refuse l'accès (401/403/429) : on ne contourne pas."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def store_path() -> Path:
    override = os.environ.get("MATCHIQ_SOURCES_DB")
    return Path(override) if override else DEFAULT_SOURCE_DB


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(path) if path else store_path()
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    init(conn)
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


DEFAULT_SOURCES = [
    ("openligadb", "OpenLigaDB", "https://api.openligadb.de", "ODbL 1.0",
     "Données OpenLigaDB (ODbL)", "free_no_key", None, 2.0, 1,
     "Calendriers/résultats allemands et autrichiens ; 60 req/min documentées, "
     "collecte volontairement limitée."),
    ("sportscore", "SportScore", "https://sportscore.com", "attribution requise",
     "Powered by SportScore", "free_no_key", 10000, 1.0, 1,
     "8 endpoints JSON, ~10 000 req/24 h/IP, lien dofollow visible exigé."),
    ("football_charts", "Football Charts (Zenodo)", "https://doi.org/10.5281/zenodo.22295583",
     "CC BY 4.0", "Football Charts / Zenodo 10.5281/zenodo.23348754", "static_dataset",
     1, 0.0, 1,
     "CSV 76 991 matchs 92 ligues 2023-2026, minutes de but ; téléchargement unique."),
    ("au_odds", "AU Odds (lucasfox.dev)", "https://lucasfox.dev/odds-api", "usage personnel",
     "Odds API by lucasfox.dev", "free_no_key", 100, 1.0, 1,
     "100 req/jour sans clé, h2h/spreads/totals, 11 books AU + Pinnacle."),
    ("touchlinewire", "Touchline Wire", "https://touchlinewire.com", "attribution requise",
     "Data by Touchline Wire (https://touchlinewire.com)", "free_no_key", None, 1.0, 1,
     "Premier League uniquement ; compositions PRÉDITES (jamais officielles)."),
    ("openfootapi", "OpenFoot API", "https://openfootapi.com", "Starter 5 000/mois",
     "OpenFoot API", "key_required", 5000, 1.0, 0,
     "Désactivé : aucune clé disponible, aucun compte créé."),
]


def register_default_sources(conn: sqlite3.Connection) -> None:
    for row in DEFAULT_SOURCES:
        conn.execute(
            "INSERT INTO source_registry(source_id, display_name, base_url, licence, attribution,"
            " tier, daily_quota, min_interval_seconds, enabled, notes)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id) DO UPDATE SET display_name=excluded.display_name,"
            " base_url=excluded.base_url, licence=excluded.licence,"
            " attribution=excluded.attribution, tier=excluded.tier,"
            " daily_quota=excluded.daily_quota, min_interval_seconds=excluded.min_interval_seconds,"
            " notes=excluded.notes",
            row,
        )
    conn.commit()


def registry(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM source_registry ORDER BY source_id")]


def requests_today(conn: sqlite3.Connection, source_id: str) -> int:
    day = datetime.now(timezone.utc).date().isoformat()
    row = conn.execute(
        "SELECT COALESCE(SUM(requests), 0) FROM source_runs WHERE source_id=? AND started_at>=?",
        (source_id, day),
    ).fetchone()
    return int(row[0] or 0)


def budget_remaining(conn: sqlite3.Connection, source_id: str) -> int | None:
    row = conn.execute(
        "SELECT daily_quota FROM source_registry WHERE source_id=?", (source_id,)
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return max(0, int(row[0]) - requests_today(conn, source_id))


@contextmanager
def run(conn: sqlite3.Connection, source_id: str, endpoint: str,
        *, dry_run: bool = False) -> Iterator[dict[str, Any]]:
    """Enregistre une exécution ; les compteurs sont mis à jour en fin de run."""
    run_id = uuid.uuid4().hex
    started = now_iso()
    info: dict[str, Any] = {"run_id": run_id, "requests": 0, "rows": 0}
    conn.execute(
        "INSERT INTO source_runs(run_id, source_id, endpoint, started_at, status, dry_run)"
        " VALUES (?,?,?,?,?,?)",
        (run_id, source_id, endpoint, started, "running", int(dry_run)),
    )
    conn.commit()
    try:
        yield info
    except Exception as exc:  # noqa: BLE001 - on journalise toute erreur
        conn.execute(
            "UPDATE source_runs SET finished_at=?, status=?, requests=?, rows_written=?, error=?"
            " WHERE run_id=?",
            (now_iso(), "failed", info["requests"], info["rows"], f"{type(exc).__name__}: {exc}",
             run_id),
        )
        conn.commit()
        raise
    else:
        conn.execute(
            "UPDATE source_runs SET finished_at=?, status=?, requests=?, rows_written=?"
            " WHERE run_id=?",
            (now_iso(), "ok", info["requests"], info["rows"], run_id),
        )
        conn.commit()


def save_payload(conn: sqlite3.Connection, source_id: str, endpoint: str,
                 params: dict[str, Any] | None, http_status: int, body: str) -> str:
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO source_raw_payloads(source_id, endpoint, params, fetched_at, http_status,"
        " sha256, bytes, body) VALUES (?,?,?,?,?,?,?,?)",
        (source_id, endpoint, json.dumps(params or {}, sort_keys=True, ensure_ascii=False),
         now_iso(), http_status, digest, len(body.encode("utf-8")), body),
    )
    conn.commit()
    return digest


def _hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def upsert_match(conn: sqlite3.Connection, source_id: str, row: dict[str, Any],
                 *, commit: bool = True) -> bool:
    """Insère ou met à jour un match source. Retourne True si la ligne est nouvelle."""
    payload_hash = _hash(row)
    existing = conn.execute(
        "SELECT payload_hash FROM source_matches WHERE source_id=? AND external_id=?",
        (source_id, row["external_id"]),
    ).fetchone()
    collected = now_iso()
    conn.execute(
        "INSERT INTO source_matches(source_id, external_id, competition_external, competition,"
        " country, season, kickoff_utc, home_team, away_team, home_goals, away_goals, home_ht,"
        " away_ht, status, venue, referee, published_at, collected_at, payload_hash, data_status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(source_id, external_id) DO UPDATE SET"
        " competition_external=excluded.competition_external, competition=excluded.competition,"
        " country=excluded.country,"
        " season=excluded.season, kickoff_utc=excluded.kickoff_utc,"
        " home_team=excluded.home_team, away_team=excluded.away_team,"
        " home_goals=excluded.home_goals,"
        " away_goals=excluded.away_goals, home_ht=excluded.home_ht, away_ht=excluded.away_ht,"
        " status=excluded.status, venue=excluded.venue, referee=excluded.referee,"
        " published_at=excluded.published_at, collected_at=excluded.collected_at,"
        " payload_hash=excluded.payload_hash, data_status=excluded.data_status",
        (
            source_id, str(row["external_id"]), row.get("competition_external"),
            row.get("competition"), row.get("country"), row.get("season"), row.get("kickoff_utc"),
            row.get("home_team"), row.get("away_team"), row.get("home_goals"),
            row.get("away_goals"), row.get("home_ht"), row.get("away_ht"),
            row.get("status"), row.get("venue"), row.get("referee"),
            row.get("published_at"), collected, payload_hash,
            row.get("data_status", "available"),
        ),
    )
    if commit:
        conn.commit()
    return existing is None or existing["payload_hash"] != payload_hash


def replace_events(conn: sqlite3.Connection, source_id: str, external_id: str,
                   events: list[dict[str, Any]]) -> int:
    conn.execute(
        "DELETE FROM source_match_events WHERE source_id=? AND external_id=?",
        (source_id, external_id),
    )
    collected = now_iso()
    for index, event in enumerate(events):
        conn.execute(
            "INSERT INTO source_match_events(source_id, external_id, event_index, minute,"
            " event_type, team, player, assist, detail, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (source_id, external_id, index, event.get("minute"), event.get("event_type"),
             event.get("team"), event.get("player"), event.get("assist"),
             event.get("detail"), collected),
        )
    return len(events)


def upsert_standings(conn: sqlite3.Connection, source_id: str, competition_external: str,
                     season: str, rows: list[dict[str, Any]]) -> int:
    collected = now_iso()
    for row in rows:
        conn.execute(
            "INSERT INTO source_standings(source_id, competition_external, season, team_external,"
            " team_name, rank, played, won, drawn, lost, goals_for, goals_against, points, form,"
            " collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id, competition_external, season, team_name) DO UPDATE SET"
            " rank=excluded.rank, played=excluded.played, won=excluded.won, drawn=excluded.drawn,"
            " lost=excluded.lost, goals_for=excluded.goals_for,"
            " goals_against=excluded.goals_against, points=excluded.points, form=excluded.form,"
            " team_external=excluded.team_external, collected_at=excluded.collected_at",
            (source_id, competition_external, season, row.get("team_external"),
             row["team_name"], row.get("rank"), row.get("played"), row.get("won"),
             row.get("drawn"), row.get("lost"), row.get("goals_for"),
             row.get("goals_against"), row.get("points"), row.get("form"), collected),
        )
    conn.commit()
    return len(rows)


def upsert_lineups(conn: sqlite3.Connection, source_id: str, club_external: str,
                   fixture_external: str | None, formation: str | None,
                   players: list[dict[str, Any]], *, is_predicted: bool,
                   published_at: str | None = None) -> int:
    collected = now_iso()
    for player in players:
        conn.execute(
            "INSERT INTO source_lineups(source_id, club_external, fixture_external,"
            " player_external, player_name, position, is_starter, formation, is_predicted,"
            " is_official, confidence, status, published_at, collected_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id, club_external, player_external, fixture_external)"
            " DO UPDATE SET player_name=excluded.player_name, position=excluded.position,"
            " is_starter=excluded.is_starter, formation=excluded.formation,"
            " is_predicted=excluded.is_predicted, is_official=excluded.is_official,"
            " confidence=excluded.confidence, status=excluded.status,"
            " published_at=excluded.published_at, collected_at=excluded.collected_at",
            (source_id, club_external, fixture_external, str(player["player_external"]),
             player.get("player_name"), player.get("position"), int(player.get("is_starter", 0)),
             formation, int(is_predicted), 0, player.get("confidence"),
             player.get("status"), published_at, collected),
        )
    conn.commit()
    return len(players)


def upsert_availability(conn: sqlite3.Connection, source_id: str,
                        rows: list[dict[str, Any]]) -> int:
    collected = now_iso()
    for row in rows:
        conn.execute(
            "INSERT INTO source_availability(source_id, player_external, player_name,"
            " club_external, status, chance_of_playing, category, expected_return, news,"
            " published_at, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id, player_external) DO UPDATE SET"
            " player_name=excluded.player_name, club_external=excluded.club_external,"
            " status=excluded.status, chance_of_playing=excluded.chance_of_playing,"
            " category=excluded.category, expected_return=excluded.expected_return,"
            " news=excluded.news, published_at=excluded.published_at,"
            " collected_at=excluded.collected_at",
            (source_id, str(row["player_external"]), row.get("player_name"),
             row.get("club_external"), row.get("status"), row.get("chance_of_playing"),
             row.get("category"), row.get("expected_return"), row.get("news"),
             row.get("published_at"), collected),
        )
    conn.commit()
    return len(rows)


def upsert_quotes(conn: sqlite3.Connection, source_id: str, quotes: list[dict[str, Any]]) -> int:
    collected = now_iso()
    written = 0
    for quote in quotes:
        conn.execute(
            "INSERT OR IGNORE INTO source_odds_quotes(source_id, event_external, bookmaker,"
            " market, selection, line, decimal_odds, captured_at, freshness_seconds, devigged_p,"
            " home_team, away_team, commence_time, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (source_id, str(quote["event_external"]), quote["bookmaker"], quote["market"],
             quote["selection"], quote.get("line"), quote["decimal_odds"],
             quote.get("captured_at"), quote.get("freshness_seconds"), quote.get("devigged_p"),
             quote.get("home_team"), quote.get("away_team"), quote.get("commence_time"),
             collected),
        )
        written += 1
    conn.commit()
    return written


def _normalize_team(name: Any) -> str:
    import re
    import unicodedata

    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\b(fc|cf|sc|ac|afc|cd|ud|sv|vfb|tsg|fsv|as|us|ss|ssc|club|calcio)\b", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


def detect_main_conflicts(conn: sqlite3.Connection, main_db: Path | str,
                          *, source_id: str = "football_charts") -> dict[str, int]:
    """Compare les scores source à la base principale (lecture seule).

    Le rapprochement se fait sur (équipes normalisées, date UTC). Aucune écriture
    dans la base principale : les écarts sont journalisés comme conflits non
    résolus, jamais écrasés.
    """
    main_path = Path(main_db)
    if not main_path.is_file():
        raise SourceError(f"Base principale introuvable : {main_path}")
    link = sqlite3.connect(f"file:{main_path.resolve().as_posix()}?mode=ro", uri=True, timeout=30)
    link.row_factory = sqlite3.Row
    try:
        history = link.execute(
            "SELECT home_team, away_team, kickoff, home_score, away_score, competition"
            " FROM historical_matches WHERE home_score IS NOT NULL"
        ).fetchall()
    finally:
        link.close()
    index: dict[tuple[str, str, str], sqlite3.Row] = {}
    for row in history:
        key = (_normalize_team(row["home_team"]), _normalize_team(row["away_team"]),
               str(row["kickoff"])[:10])
        index.setdefault(key, row)

    rows = conn.execute(
        "SELECT external_id, home_team, away_team, kickoff_utc, home_goals, away_goals"
        " FROM source_matches WHERE source_id=? AND home_goals IS NOT NULL", (source_id,)
    ).fetchall()
    stats = {"compared": 0, "matched": 0, "identical": 0, "conflicts": 0}
    detected = now_iso()
    for row in rows:
        key = (_normalize_team(row["home_team"]), _normalize_team(row["away_team"]),
               str(row["kickoff_utc"])[:10])
        main = index.get(key)
        if main is None:
            continue
        stats["compared"] += 1
        if (main["home_score"], main["away_score"]) == (row["home_goals"], row["away_goals"]):
            stats["identical"] += 1
            stats["matched"] += 1
            continue
        stats["conflicts"] += 1
        conn.execute(
            "INSERT INTO source_conflicts(source_id, source_external_id, home_team, away_team,"
            " kickoff_utc, source_home_goals, source_away_goals, main_home_goals, main_away_goals,"
            " main_competition, detected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id, source_external_id) DO UPDATE SET"
            " source_home_goals=excluded.source_home_goals,"
            " source_away_goals=excluded.source_away_goals,"
            " main_home_goals=excluded.main_home_goals,"
            " main_away_goals=excluded.main_away_goals, detected_at=excluded.detected_at",
            (source_id, row["external_id"], row["home_team"], row["away_team"],
             row["kickoff_utc"], row["home_goals"], row["away_goals"],
             main["home_score"], main["away_score"], main["competition"], detected),
        )
    conn.commit()
    return stats


def coverage(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Couverture réelle par source, lue dans le staging (aucune estimation)."""
    out = []
    for row in conn.execute("SELECT * FROM source_registry ORDER BY source_id"):
        source_id = row["source_id"]
        counts = {
            "matches": conn.execute(
                "SELECT COUNT(*) FROM source_matches WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "matches_with_score": conn.execute(
                "SELECT COUNT(*) FROM source_matches WHERE source_id=? AND home_goals IS NOT NULL",
                (source_id,),
            ).fetchone()[0],
            "events": conn.execute(
                "SELECT COUNT(*) FROM source_match_events WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "standings": conn.execute(
                "SELECT COUNT(*) FROM source_standings WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "lineups": conn.execute(
                "SELECT COUNT(*) FROM source_lineups WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "availability": conn.execute(
                "SELECT COUNT(*) FROM source_availability WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "odds_quotes": conn.execute(
                "SELECT COUNT(*) FROM source_odds_quotes WHERE source_id=?", (source_id,)
            ).fetchone()[0],
            "raw_payloads": conn.execute(
                "SELECT COUNT(*) FROM source_raw_payloads WHERE source_id=?", (source_id,)
            ).fetchone()[0],
        }
        last = conn.execute(
            "SELECT started_at, status FROM source_runs WHERE source_id=?"
            " ORDER BY started_at DESC LIMIT 1", (source_id,)
        ).fetchone()
        out.append({
            "source_id": source_id,
            "display_name": row["display_name"],
            "tier": row["tier"],
            "licence": row["licence"],
            "attribution": row["attribution"],
            "enabled": bool(row["enabled"]),
            "daily_quota": row["daily_quota"],
            "requests_today": requests_today(conn, source_id),
            "last_run_at": last["started_at"] if last else None,
            "last_run_status": last["status"] if last else None,
            **counts,
        })
    return out
