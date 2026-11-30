"""Football Charts (Zenodo, CC BY 4.0) : 76 991 résultats avec minutes de but.

Le fichier ne contient ni compositions, ni joueurs, ni cotes. Les minutes de
but n'indiquent pas le buteur : elles sont stockées comme événements `goal` avec
équipe et joueur NULL, jamais attribuées par déduction.
"""
from __future__ import annotations

import csv
import hashlib
import io
from typing import Any

from backend.app.sources import store

SOURCE_ID = "football_charts"
CSV_URL = "https://zenodo.org/api/records/23348754/files/football_charts_matches.csv/content"
ATTRIBUTION = "Match results and goal times by football-charts.com (CC BY 4.0)"
PUBLICATION_DATE = "2026-10-13"  # version 2026.10 du jeu de données
REQUIRED_COLUMNS = {
    "league", "league_name", "country", "season", "match_date", "time", "kickoff_utc",
    "home_team", "away_team", "ht_result", "ft_result", "home_goals", "away_goals",
    "total_goals", "result", "first_goal_time", "all_goal_times",
}


def _int(value: Any) -> int | None:
    text = str(value if value is not None else "").strip()
    if text == "":
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _score(pair: str | None) -> tuple[int | None, int | None]:
    text = str(pair or "").strip()
    if ":" not in text:
        return None, None
    home, away = text.split(":", 1)
    return _int(home), _int(away)


def external_id(row: dict[str, str]) -> str:
    raw = "|".join(str(row.get(key) or "") for key in
                   ("league", "season", "match_date", "home_team", "away_team"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def parse_row(row: dict[str, str]) -> dict[str, Any]:
    home_goals = _int(row.get("home_goals"))
    away_goals = _int(row.get("away_goals"))
    home_ht, away_ht = _score(row.get("ht_result"))
    kickoff = (row.get("kickoff_utc") or "").strip() or None
    if not kickoff and (row.get("match_date") or "").strip():
        clock = (row.get("time") or "").strip() or "00:00"
        kickoff = f"{row['match_date'].strip()}T{clock}:00Z"
    return {
        "external_id": external_id(row),
        "competition_external": (row.get("league") or "").strip() or None,
        "competition": (row.get("league_name") or "").strip() or None,
        "country": (row.get("country") or "").strip() or None,
        "season": (row.get("season") or "").strip() or None,
        "kickoff_utc": kickoff,
        "home_team": (row.get("home_team") or "").strip() or None,
        "away_team": (row.get("away_team") or "").strip() or None,
        "home_goals": home_goals,
        "away_goals": away_goals,
        "home_ht": home_ht,
        "away_ht": away_ht,
        "status": "finished" if home_goals is not None and away_goals is not None else "unknown",
        "venue": None,
        "referee": None,
        "published_at": PUBLICATION_DATE,
        "data_status": "available" if home_goals is not None else "not_available",
    }


def parse_goals(row: dict[str, str]) -> list[dict[str, Any]]:
    raw = (row.get("all_goal_times") or "").strip()
    if not raw:
        return []
    events = []
    for chunk in raw.split(","):
        minute = _int(chunk)
        if minute is None:
            continue
        events.append({
            "minute": minute,
            "event_type": "goal",
            "team": None,      # non fourni par le jeu de données
            "player": None,    # non fourni : aucune attribution déduite
            "assist": None,
            "detail": "minute de but sans buteur (dataset Football Charts)",
        })
    return events


def collect(conn, client, *, max_rows: int | None = None, dry_run: bool = False,
            csv_url: str = CSV_URL) -> dict[str, Any]:
    stats = {"source": SOURCE_ID, "rows_read": 0, "matches": 0, "events": 0,
             "competitions": set(), "seasons": set(), "missing_columns": [],
             "integrity": {"goal_count_mismatch": 0, "score_missing": 0,
                           "kickoff_missing": 0}}
    with store.run(conn, SOURCE_ID, "csv:football_charts_matches", dry_run=dry_run) as run_info:
        text = client.get_text(csv_url, allow_network=not dry_run)
        reader = csv.DictReader(io.StringIO(text))
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        stats["missing_columns"] = sorted(missing)
        if missing:
            raise store.SourceError(f"Colonnes absentes du CSV : {sorted(missing)}")
        batch = 0
        for index, row in enumerate(reader):
            if max_rows and index >= max_rows:
                break
            parsed = parse_row(row)
            if not parsed["home_team"] or not parsed["away_team"]:
                continue
            store.upsert_match(conn, SOURCE_ID, parsed, commit=False)
            events = parse_goals(row)
            if events:
                store.replace_events(conn, SOURCE_ID, parsed["external_id"], events)
            total = (parsed["home_goals"] or 0) + (parsed["away_goals"] or 0)
            if events and len(events) != total:
                stats["integrity"]["goal_count_mismatch"] += 1
            if parsed["home_goals"] is None:
                stats["integrity"]["score_missing"] += 1
            if not parsed["kickoff_utc"]:
                stats["integrity"]["kickoff_missing"] += 1
            stats["rows_read"] += 1
            stats["matches"] += 1
            stats["events"] += len(events)
            stats["competitions"].add(parsed["competition_external"])
            stats["seasons"].add(parsed["season"])
            batch += 1
            if batch >= 2000:
                conn.commit()
                batch = 0
        conn.commit()
        run_info["rows"] = stats["matches"]
        run_info["requests"] = 1
    stats["competitions"] = len(stats["competitions"])
    stats["seasons"] = sorted(s for s in stats["seasons"] if s)
    return stats
