"""Inventaire P0 de MatchIQ 3.0 — mesures réelles, aucune estimation.

Le script ne modifie rien : il lit `backend/matchiq.sqlite3` et écrit un
rapport JSON + Markdown. Il sert de source unique aux documents
`docs/matchiq-v3/executive-diagnostic.md` et voisins.

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_inventory
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_inventory --out-dir reports/p0
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.match_identity import competition_family, normalize_team, parse_datetime
from backend.app.v2.journal import fixture_key

TARGET_COMPETITIONS: tuple[tuple[str, str], ...] = (
    ("Premier League (Angleterre)", "england premier league"),
    ("Championship (Angleterre)", "england championship"),
    ("Ligue 1 (France)", "france ligue 1"),
    ("Ligue 2 (France)", "france ligue 2"),
    ("La Liga (Espagne)", "spain la liga"),
    ("Segunda División (Espagne)", "spain la liga 2"),
    ("Serie A (Italie)", "italy serie a"),
    ("Serie B (Italie)", "italy serie b"),
    ("Bundesliga (Allemagne)", "germany bundesliga"),
    ("2. Bundesliga (Allemagne)", "germany 2 bundesliga"),
    ("Eredivisie (Pays-Bas)", "netherlands eredivisie"),
    ("Primeira Liga (Portugal)", "portugal primeira liga"),
    ("Premiership (Écosse)", "scotland premiership"),
    ("UEFA Champions League", "uefa champions league"),
    ("UEFA Europa League", "uefa europa league"),
    ("UEFA Conference League", "uefa conference league"),
)

STAT_INDICATORS = (
    "minutes", "starts", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "saves", "tackles", "recoveries", "bonus", "bps",
    "yellow_cards", "red_cards", "shots", "shots_on_target", "key_passes",
    "xg", "xa", "expected_goals", "expected_assists",
    "expected_goal_involvements", "expected_goals_conceded",
)


def _number(value: Any) -> float | None:
    """Convertit une valeur numérique, y compris les décimales sérialisées en texte."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def season_label(value: Any) -> str | None:
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    start = parsed.year if parsed.month >= 7 else parsed.year - 1
    return f"{start}/{str(start + 1)[-2:]}"


def _iso(value: Any) -> str | None:
    parsed = parse_datetime(value)
    return parsed.isoformat() if parsed else None


def _age_hours(value: Any, now: datetime) -> float | None:
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    return round((now - parsed).total_seconds() / 3600.0, 2)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _count(conn: sqlite3.Connection, table: str) -> int | None:
    if not _table_exists(conn, table):
        return None
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _historical(conn: sqlite3.Connection, now: datetime) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source FROM historical_matches"
        )
    ]
    families = Counter()
    seasons = Counter()
    teams: set[tuple[str, str]] = set()
    team_cache: dict[tuple[str, str], str] = {}

    def canonical(team: str, competition: str) -> str:
        cache_key = (competition, team)
        if cache_key not in team_cache:
            team_cache[cache_key] = normalize_team(team, competition) or team.casefold()
        return team_cache[cache_key]

    identity_groups: dict[tuple[str, str, str, str], list[tuple[int, int]]] = defaultdict(list)
    missing_id = 0
    same_team = 0
    negative = 0
    future = 0
    empty_competition = 0
    goals = 0
    home_wins = draws = away_wins = 0

    for row in rows:
        family = competition_family(row["competition"]) or str(row["competition"] or "inconnue")
        families[family] += 1
        season = season_label(row["kickoff"])
        if season:
            seasons[season] += 1
        home = canonical(str(row["home_team"] or ""), str(row["competition"] or ""))
        away = canonical(str(row["away_team"] or ""), str(row["competition"] or ""))
        teams.add((family, home))
        teams.add((family, away))
        if row["id"] is None:
            missing_id += 1
        if not row["competition"]:
            empty_competition += 1
        if home and home == away:
            same_team += 1
        hs, aws = int(row["home_score"]), int(row["away_score"])
        if hs < 0 or aws < 0:
            negative += 1
        goals += hs + aws
        if hs > aws:
            home_wins += 1
        elif hs == aws:
            draws += 1
        else:
            away_wins += 1
        parsed = parse_datetime(row["kickoff"])
        if parsed and parsed > now:
            future += 1
        day = str(row["kickoff"] or "")[:10]
        identity_groups[(family, home, away, day)].append((hs, aws))

    groups = [scores for scores in identity_groups.values() if len(scores) > 1]
    duplicates_extra = sum(len(scores) - 1 for scores in groups)
    conflicting = sum(1 for scores in groups if len(set(scores)) > 1)
    total = len(rows) or 1
    kickoffs = [parse_datetime(row["kickoff"]) for row in rows]
    kickoffs = [value for value in kickoffs if value]
    sources = Counter(str(row["data_source"] or "inconnue") for row in rows)

    report = {
        "matches": len(rows),
        "min_kickoff": min(kickoffs).isoformat() if kickoffs else None,
        "max_kickoff": max(kickoffs).isoformat() if kickoffs else None,
        "seasons": len(seasons),
        "competition_families": len(families),
        "competition_labels": conn.execute(
            "SELECT COUNT(DISTINCT competition) FROM historical_matches"
        ).fetchone()[0],
        "canonical_teams": len(teams),
        "avg_goals_per_match": round(goals / total, 3),
        "home_win_rate": round(home_wins / total, 4),
        "draw_rate": round(draws / total, 4),
        "away_win_rate": round(away_wins / total, 4),
        "missing_ids": missing_id,
        "future_rows": future,
        "empty_competition": empty_competition,
        "same_team_rows": same_team,
        "negative_score_rows": negative,
        "duplicate_identity_groups": len(groups),
        "duplicate_extra_rows": duplicates_extra,
        "duplicate_conflicting_score_groups": conflicting,
        "by_season": [
            {"season": season, "matches": count}
            for season, count in sorted(seasons.items())[-15:]
        ],
        "top_families": [
            {"family": family, "matches": count}
            for family, count in families.most_common(20)
        ],
        "sources": [
            {"source": source, "matches": count}
            for source, count in sources.most_common()
        ],
    }
    return report, rows


def _target_matrix(rows: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    current = season_label(now.isoformat())
    matrix: list[dict[str, Any]] = []
    for label, family in TARGET_COMPETITIONS:
        selected = [row for row in rows if competition_family(row["competition"]) == family]
        seasons = Counter(season_label(row["kickoff"]) for row in selected)
        teams = {str(row["home_team"]) for row in selected} | {str(row["away_team"]) for row in selected}
        last = max((parse_datetime(row["kickoff"]) for row in selected if parse_datetime(row["kickoff"])), default=None)
        current_count = seasons.get(current, 0)
        if not selected:
            status = "absente"
        elif len(selected) < 50:
            status = "insuffisante"
        elif current_count == 0:
            status = "historique seulement"
        else:
            status = "couverte"
        matrix.append(
            {
                "name": label,
                "family": family,
                "results": len(selected),
                "teams": len(teams),
                "seasons": len(seasons),
                "current_season": current,
                "current_season_results": current_count,
                "last_result": last.isoformat() if last else None,
                "days_since_last_result": (now - last).days if last else None,
                "status": status,
            }
        )
    return matrix


def _upcoming(conn: sqlite3.Connection, now: datetime) -> dict[str, Any]:
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT id, competition, home_team, away_team, kickoff, home_score, "
            "away_score FROM matches"
        )
    ]
    unscored = [row for row in rows if row["home_score"] is None or row["away_score"] is None]
    future = []
    past_unscored = []
    for row in unscored:
        parsed = parse_datetime(row["kickoff"])
        if parsed is None:
            continue
        if parsed >= now:
            future.append((parsed, row))
        else:
            past_unscored.append((parsed, row))
    future.sort(key=lambda item: item[0])
    today = now.date()
    next_7d = [item for item in future if (item[0].date() - today).days <= 7]
    by_competition = Counter(str(row["competition"]) for _, row in future)
    by_competition_all = Counter(str(row["competition"]) for _, row in past_unscored)
    return {
        "fixtures_total": len(rows),
        "scored": len(rows) - len(unscored),
        "unscored": len(unscored),
        "future": len(future),
        "today": sum(1 for parsed, _ in future if parsed.date() == today),
        "next_7_days": len(next_7d),
        "past_unscored": len(past_unscored),
        "next_kickoff": future[0][0].isoformat() if future else None,
        "last_kickoff": future[-1][0].isoformat() if future else None,
        "future_by_competition": [
            {"competition": competition, "matches": count}
            for competition, count in by_competition.most_common(12)
        ],
        "past_unscored_by_competition": [
            {"competition": competition, "matches": count}
            for competition, count in by_competition_all.most_common(12)
        ],
        "last_updated_at": conn.execute("SELECT MAX(updated_at) FROM matches").fetchone()[0],
    }


def _players(conn: sqlite3.Connection, historical_rows: list[dict[str, Any]]) -> dict[str, Any]:
    stats_rows = [
        dict(row)
        for row in conn.execute(
            "SELECT source, player_key, team_name, competition_name, season, fixture_key, "
            "fixture_date, observed_at, stats_json FROM player_match_stats"
        )
    ]
    hist_keys = {
        fixture_key(
            {
                "competition": row["competition"],
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "kickoff": row["kickoff"],
            }
        )
        for row in historical_rows
    }
    stat_keys = {row["fixture_key"] for row in stats_rows if row["fixture_key"]}
    matched_keys = stat_keys & hist_keys
    linked_rows = sum(1 for row in stats_rows if row["fixture_key"] in matched_keys)

    # Seconde mesure, volontairement plus permissive : même jour et même équipe,
    # sans dépendre du libellé de compétition (qui varie selon la source).
    historical_team_day: set[tuple[str, str]] = set()
    for row in historical_rows:
        day = str(row["kickoff"] or "")[:10]
        competition = str(row["competition"] or "")
        for side in ("home_team", "away_team"):
            team = normalize_team(str(row[side] or ""), competition)
            if team:
                historical_team_day.add((day, team))
    linked_team_day_rows = 0
    linked_team_day_players: set[str] = set()
    for row in stats_rows:
        day = str(row["fixture_date"] or "")[:10]
        team = normalize_team(
            str(row["team_name"] or ""), str(row["competition_name"] or "")
        )
        if (day, team) in historical_team_day:
            linked_team_day_rows += 1
            linked_team_day_players.add(row["player_key"])

    by_source = Counter(row["source"] for row in stats_rows)
    by_competition = Counter(str(row["competition_name"]) for row in stats_rows)
    by_season = Counter(str(row["season"]) for row in stats_rows)
    players_by_source: dict[str, set[str]] = defaultdict(set)
    players_with_minutes: set[str] = set()
    players_with_xg: set[str] = set()
    indicator_rows = Counter()
    indicator_totals = Counter()
    minutes_total = 0
    for row in stats_rows:
        players_by_source[row["source"]].add(row["player_key"])
        try:
            stats = json.loads(row["stats_json"] or "{}")
        except (TypeError, ValueError):
            stats = {}
        if not isinstance(stats, dict) or "statistics" in stats:
            continue
        minutes = _number(stats.get("minutes"))
        if minutes is not None:
            minutes_total += int(minutes)
            if minutes > 0:
                players_with_minutes.add(row["player_key"])
        for key in STAT_INDICATORS:
            value = _number(stats.get(key))
            if value is not None:
                indicator_rows[key] += 1
                indicator_totals[key] += value
        if _number(stats.get("expected_goals")) is not None or _number(stats.get("xg")) is not None:
            players_with_xg.add(row["player_key"])

    observed = [row["observed_at"] for row in stats_rows if row["observed_at"]]
    dates = [row["fixture_date"] for row in stats_rows if row["fixture_date"]]
    return {
        "profiles": _count(conn, "players"),
        "external_ids": _count(conn, "player_external_ids"),
        "profiles_with_canonical_team": conn.execute(
            "SELECT COUNT(*) FROM players WHERE canonical_team_id IS NOT NULL AND canonical_team_id <> ''"
        ).fetchone()[0],
        "memberships": _count(conn, "player_team_memberships"),
        "stats_rows": len(stats_rows),
        "players_with_stats": len({row["player_key"] for row in stats_rows}),
        "players_with_minutes": len(players_with_minutes),
        "players_by_source": {source: len(keys) for source, keys in players_by_source.items()},
        "stats_by_source": dict(by_source),
        "stats_by_competition": dict(by_competition.most_common(10)),
        "stats_by_season": dict(sorted(by_season.items())),
        "minutes_total": minutes_total,
        "fixture_keys": len(stat_keys),
        "fixture_keys_matched_to_history": len(matched_keys),
        "stats_rows_linked_to_history": linked_rows,
        "players_linked_to_history": len({row["player_key"] for row in stats_rows if row["fixture_key"] in matched_keys}),
        "stats_rows_linked_by_team_day": linked_team_day_rows,
        "players_linked_by_team_day": len(linked_team_day_players),
        "fixture_date_min": min(dates) if dates else None,
        "fixture_date_max": max(dates) if dates else None,
        "observed_at_min": min(observed) if observed else None,
        "observed_at_max": max(observed) if observed else None,
        "ratings_rows": _count(conn, "player_ratings"),
        "rated_players": conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_ratings"
        ).fetchone()[0],
        "ratings_models": [
            {"model": row[0], "rows": row[1]}
            for row in conn.execute(
                "SELECT model_version, COUNT(*) FROM player_ratings GROUP BY model_version"
            )
        ],
        "lineups": _count(conn, "lineups"),
        "availability_events": _count(conn, "availability_events"),
        "players_with_xg": len(players_with_xg),
        "indicator_rows": dict(indicator_rows),
        "indicator_totals": {key: round(value, 3) for key, value in indicator_totals.items()},
        "xg_rows": indicator_rows.get("xg", 0) + indicator_rows.get("expected_goals", 0),
        "xa_rows": indicator_rows.get("xa", 0) + indicator_rows.get("expected_assists", 0),
    }


def _odds(conn: sqlite3.Connection, now: datetime) -> dict[str, Any]:
    cache_rows = [
        dict(row)
        for row in conn.execute(
            "SELECT fixture_id, match_id, captured_at, status FROM matchiq_odds_cache"
        )
    ]
    ok = [row for row in cache_rows if str(row["status"]).lower() == "ok"]
    future_ids = {
        str(row["id"])
        for row in conn.execute(
            "SELECT id, kickoff FROM matches WHERE home_score IS NULL AND away_score IS NULL"
        )
        if (parse_datetime(row["kickoff"]) or now) >= now
    }
    captured = [parse_datetime(row["captured_at"]) for row in cache_rows if row["captured_at"]]
    captured = [value for value in captured if value]
    return {
        "manual_rows": _count(conn, "matchiq_manual_odds"),
        "manual_revisions": _count(conn, "matchiq_manual_odds_revisions"),
        "cache_rows": len(cache_rows),
        "cache_ok": len(ok),
        "cache_without_odds": sum(1 for row in cache_rows if str(row["status"]).lower() != "ok"),
        "captured_at_min": min(captured).isoformat() if captured else None,
        "captured_at_max": max(captured).isoformat() if captured else None,
        "age_hours_latest": _age_hours(max(captured).isoformat(), now) if captured else None,
        "ok_matches": len({str(row["match_id"]) for row in ok if row["match_id"]}),
        "ok_on_future_matches": len(
            {
                str(row["match_id"])
                for row in ok
                if str(row["match_id"]) in future_ids
            }
        ),
    }


def _freshness(conn: sqlite3.Connection, historical: dict[str, Any], players: dict[str, Any],
               odds: dict[str, Any], now: datetime) -> dict[str, Any]:
    sync = []
    if _table_exists(conn, "matchiq_source_sync_status"):
        sync = [
            {
                "source": row["source"],
                "last_attempt": row["last_attempt"],
                "last_success": row["last_success"],
                "status": row["status"],
                "message": row["message"],
            }
            for row in conn.execute(
                "SELECT source, last_attempt, last_success, status, message "
                "FROM matchiq_source_sync_status ORDER BY source"
            )
        ]
    ratings_latest = conn.execute("SELECT MAX(computed_at) FROM player_ratings").fetchone()[0]
    return {
        "results": {
            "last_result_kickoff": historical["max_kickoff"],
            "age_days": None
            if not historical["max_kickoff"]
            else (now - parse_datetime(historical["max_kickoff"])).days,
            "max_age_days_before_stale": 1,
        },
        "fixtures": {
            "last_update": conn.execute("SELECT MAX(updated_at) FROM matches").fetchone()[0],
            "age_hours": _age_hours(
                conn.execute("SELECT MAX(updated_at) FROM matches").fetchone()[0], now
            ),
        },
        "player_stats": {
            "last_observed": players["observed_at_max"],
            "age_hours": _age_hours(players["observed_at_max"], now),
        },
        "player_profiles": {
            "last_computed": ratings_latest,
            "age_hours": _age_hours(ratings_latest, now),
        },
        "odds": {
            "last_capture": odds["captured_at_max"],
            "age_hours": odds["age_hours_latest"],
        },
        "lineups": {"rows": players["lineups"], "status": "jamais alimenté"},
        "availability": {"rows": players["availability_events"], "status": "jamais alimenté"},
        "official_standings": {
            "rows": _count(conn, "matchiq_sportapi_standings"),
            "status": "aucun classement officiel stocké",
        },
        "source_sync": sync,
    }


def _quality(conn: sqlite3.Connection) -> dict[str, Any]:
    queue = []
    if _table_exists(conn, "entity_resolution_queue"):
        queue = [
            {"entity_type": row[0], "reason": row[1], "count": row[2]}
            for row in conn.execute(
                "SELECT entity_type, reason, COUNT(*) FROM entity_resolution_queue "
                "WHERE status='open' GROUP BY entity_type, reason ORDER BY 3 DESC"
            )
        ]
    return {
        "entity_queue_open": _count(conn, "entity_resolution_queue"),
        "entity_queue_by_reason": queue,
        "match_conflicts": _count(conn, "matchiq_match_conflicts"),
        "match_observations": _count(conn, "matchiq_match_observations"),
        "fixture_sources": _count(conn, "fixture_sources"),
        "registry_teams": _count(conn, "teams"),
        "registry_aliases": _count(conn, "team_aliases"),
        "competitions_registry": _count(conn, "competitions"),
    }


def _automation(conn: sqlite3.Connection) -> dict[str, Any]:
    from backend.app.v2.refresh import JOB_MIN_INTERVAL_HOURS

    states = []
    if _table_exists(conn, "player_sync_state"):
        states = [
            {
                "job": row["job_key"],
                "last_success": row["last_success_at"],
                "status": row["last_status"],
            }
            for row in conn.execute(
                "SELECT job_key, last_success_at, last_status FROM player_sync_state "
                "WHERE source='matchiq_v2' AND job_key <> 'refresh:lock' ORDER BY job_key"
            )
        ]
    return {
        "jobs": [
            {"job": job, "min_interval_hours": hours}
            for job, hours in JOB_MIN_INTERVAL_HOURS.items()
        ],
        "last_runs": states,
        "scheduler": "aucun ordonnanceur embarqué : exécution explicite (CLI/POST)",
        "network_on_page_open": False,
    }


def build_inventory(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    db_path: str = "backend/matchiq.sqlite3",
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    now = now or _now()
    historical, rows = _historical(conn, now)
    players = _players(conn, rows)
    odds = _odds(conn, now)
    report = {
        "generated_at": now.isoformat(),
        "database": {
            "path": db_path,
            "size_bytes": Path(db_path).stat().st_size
            if Path(db_path).exists()
            else None,
            "tables": {
                table: _count(conn, table)
                for table in (
                    "historical_matches", "matches", "competitions", "teams",
                    "team_aliases", "players", "player_match_stats", "player_ratings",
                    "lineups", "availability_events", "predictions",
                    "prediction_outcomes", "calibration_models", "matchiq_manual_odds",
                    "matchiq_odds_cache",
                )
            },
        },
        "historical": historical,
        "target_competitions": _target_matrix(rows, now),
        "upcoming": _upcoming(conn, now),
        "players": players,
        "odds": odds,
        "quality": _quality(conn),
        "freshness": _freshness(conn, historical, players, odds, now),
        "automation": _automation(conn),
        "predictions": {
            "live": conn.execute(
                "SELECT COUNT(*) FROM predictions WHERE is_backtest=0"
            ).fetchone()[0],
            "backtest": conn.execute(
                "SELECT COUNT(*) FROM predictions WHERE is_backtest=1"
            ).fetchone()[0],
            "live_settled": conn.execute(
                "SELECT COUNT(*) FROM prediction_outcomes o JOIN predictions p "
                "ON p.prediction_id=o.prediction_id WHERE p.is_backtest=0"
            ).fetchone()[0],
            "backtest_settled": conn.execute(
                "SELECT COUNT(*) FROM prediction_outcomes o JOIN predictions p "
                "ON p.prediction_id=o.prediction_id WHERE p.is_backtest=1"
            ).fetchone()[0],
            "calibration_models": _count(conn, "calibration_models"),
            "calibration_validated": conn.execute(
                "SELECT COUNT(*) FROM calibration_models WHERE status LIKE 'validated%'"
            ).fetchone()[0],
        },
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    historical = report["historical"]
    upcoming = report["upcoming"]
    players = report["players"]
    odds = report["odds"]
    freshness = report["freshness"]
    predictions = report["predictions"]

    lines = [
        "# MatchIQ 3.0 — inventaire P0 mesuré",
        "",
        f"Généré le {report['generated_at']} depuis `backend/matchiq.sqlite3`.",
        "Aucune valeur estimée : chaque ligne provient d'une requête SQL.",
        "",
        "## Volumes",
        "",
        "| Objet | Valeur |",
        "|---|---|",
        f"| Résultats historiques | {historical['matches']:,} |".replace(",", " "),
        f"| Saisons distinctes | {historical['seasons']} |",
        f"| Familles de compétitions | {historical['competition_families']} |",
        f"| Libellés de compétitions | {historical['competition_labels']} |",
        f"| Équipes canoniques (famille + nom) | {historical['canonical_teams']:,} |".replace(",", " "),
        f"| Rencontres à venir (`matches`) | {upcoming['future']:,} |".replace(",", " "),
        f"| Fixtures passées sans score | {upcoming['past_unscored']:,} |".replace(",", " "),
        f"| Joueurs (profils) | {players['profiles']:,} |".replace(",", " "),
        f"| Joueurs avec statistiques | {players['players_with_stats']:,} |".replace(",", " "),
        f"| Lignes de statistiques individuelles | {players['stats_rows']:,} |".replace(",", " "),
        f"| Lignes rattachées à un résultat historique | {players['stats_rows_linked_to_history']:,} |".replace(",", " "),
        f"| Compositions (`lineups`) | {players['lineups']:,} |".replace(",", " "),
        f"| Absences (`availability_events`) | {players['availability_events']:,} |".replace(",", " "),
        f"| Cotes manuelles | {odds['manual_rows']:,} |".replace(",", " "),
        f"| Instantanés de cotes | {odds['cache_rows']} (dont {odds['cache_ok']} exploitables) |",
        f"| Prédictions live | {predictions['live']:,} |".replace(",", " "),
        f"| Prédictions de backtest | {predictions['backtest']:,} |".replace(",", " "),
        f"| Prédictions live réglées | {predictions['live_settled']:,} |".replace(",", " "),
        "",
        "## Couverture des compétitions cibles",
        "",
        "| Compétition | Résultats | Saison en cours | Dernier résultat | Statut |",
        "|---|---:|---:|---|---|",
    ]
    for item in report["target_competitions"]:
        lines.append(
            f"| {item['name']} | {item['results']} | {item['current_season_results']} | "
            f"{str(item['last_result'] or '—')[:10]} | {item['status']} |"
        )
    lines += [
        "",
        "## Fraîcheur",
        "",
        "| Donnée | Dernière mise à jour | Âge |",
        "|---|---|---|",
        f"| Résultats | {str(freshness['results']['last_result_kickoff'] or '—')[:10]} | "
        f"{freshness['results']['age_days']} j |",
        f"| Calendrier (`matches`) | {str(freshness['fixtures']['last_update'] or '—')[:19]} | "
        f"{freshness['fixtures']['age_hours']} h |",
        f"| Statistiques joueurs | {str(freshness['player_stats']['last_observed'] or '—')[:19]} | "
        f"{freshness['player_stats']['age_hours']} h |",
        f"| Profils joueurs | {str(freshness['player_profiles']['last_computed'] or '—')[:19]} | "
        f"{freshness['player_profiles']['age_hours']} h |",
        f"| Cotes | {str(freshness['odds']['last_capture'] or '—')[:19]} | "
        f"{freshness['odds']['age_hours']} h |",
        f"| Compositions | — | jamais alimenté |",
        f"| Classements officiels | — | jamais stocké |",
        "",
        "## Intégrité",
        "",
        f"- Identifiants historiques NULL : **{historical['missing_ids']}**.",
        f"- Groupes de doublons d'identité : **{historical['duplicate_identity_groups']}** "
        f"({historical['duplicate_extra_rows']} ligne(s) excédentaire(s), "
        f"{historical['duplicate_conflicting_score_groups']} avec scores divergents).",
        f"- Rencontres historiques futures : **{historical['future_rows']}**.",
        f"- Lignes avec équipes identiques : **{historical['same_team_rows']}**.",
        f"- File de résolution d'entités ouverte : **{report['quality']['entity_queue_open']}**.",
        "",
        "## Limites mesurées",
        "",
        f"- `fixture_key` des stats : {players['fixture_keys']} rencontres distinctes, "
        f"dont {players['fixture_keys_matched_to_history']} retrouvées dans l'historique ; "
        f"{players['stats_rows_linked_to_history']} lignes sur {players['stats_rows']} sont liées par identité exacte, "
        f"{players['stats_rows_linked_by_team_day']} par date + équipe.",
        f"- xG par rencontre : {players['xg_rows']} ligne(s) ; xA : {players['xa_rows']} ligne(s) ; "
        f"{players['players_with_xg']} joueur(s) avec xG.",
        f"- Cotes sur un match futur : {odds['ok_on_future_matches']}.",
        f"- Fixtures passées sans score : {upcoming['past_unscored']}.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inventaire P0 MatchIQ 3.0")
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--out-dir", default="reports/matchiq_v3_p0")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(args.db)
    try:
        report = build_inventory(conn, db_path=args.db)
    finally:
        conn.close()
    (out_dir / "inventory.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "inventory.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({
        "out_dir": str(out_dir),
        "historical": report["historical"]["matches"],
        "future": report["upcoming"]["future"],
        "past_unscored": report["upcoming"]["past_unscored"],
        "players_with_stats": report["players"]["players_with_stats"],
        "stats_linked": report["players"]["stats_rows_linked_to_history"],
        "missing_ids": report["historical"]["missing_ids"],
        "odds_future": report["odds"]["ok_on_future_matches"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
