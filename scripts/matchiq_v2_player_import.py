"""Import des statistiques individuelles réelles (source publique FPL).

Pourquoi FPL : c'est la seule source déjà intégrée au projet qui expose, sans
clé ni compte, une statistique **par joueur et par rencontre** (minutes, titu-
larisation, buts, passes, xG, xA, arrêts, cartons...) pour une compétition
réellement présente dans `historical_matches` (Premier League).

Ce que ce script fait :
1. télécharge `bootstrap-static` et `fixtures` (une fois, mis en cache disque) ;
2. crée/actualise les profils joueurs et leurs appartenances de club ;
3. télécharge `element-summary/{id}` pour chaque joueur et enregistre chaque
   rencontre dans `player_match_stats` (une ligne par joueur et par match) ;
4. rattache chaque ligne à la rencontre correspondante de la base
   (`fixture_key`) quand l'identité est résoluble, sinon laisse `fixture_key`
   vide et le compte dans le rapport ;
5. écrit la provenance (source, `captured_at`, `observed_at`, fiabilité) et un
   résumé reproductible dans `reports/`.

Aucune donnée n'est inventée : un champ absent du fournisseur reste absent.

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_player_import \
        --db backend/matchiq.sqlite3 --max-players 0 --delay 0.12
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BASE_URL = "https://fantasy.premierleague.com/api"
SOURCE = "fpl"
COMPETITION_ID = "39"
COMPETITION_NAME = "Premier League"
FAMILY = "england premier league"
RELIABILITY = 0.9  # flux public, non contractuel : fiable mais pas officiel sous contrat
DEFAULT_CACHE = Path("backend/.cache/fpl")
UA = "MatchIQ/2.0 (+local research; contact: owner)"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _slug(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text).split())


class FetchError(RuntimeError):
    pass


class Fetcher:
    """Téléchargement poli avec cache disque, reprise et compteur d'appels."""

    def __init__(
        self,
        cache_dir: Path,
        delay: float = 0.12,
        refresh: bool = False,
        max_age_hours: float | None = None,
    ) -> None:
        self.cache_dir = cache_dir
        self.delay = max(0.0, delay)
        self.refresh = refresh
        self.max_age_hours = max_age_hours
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.requests_made = 0
        self.cache_hits = 0

    def _cache_valid(self, path: Path) -> bool:
        if not path.exists() or self.refresh:
            return False
        if self.max_age_hours is None:
            return True
        age_hours = (time.time() - path.stat().st_mtime) / 3600.0
        return age_hours <= self.max_age_hours

    def get(self, endpoint: str) -> Any:
        safe = endpoint.strip("/").replace("/", "_")
        path = self.cache_dir / f"{safe}.json"
        if self._cache_valid(path):
            self.cache_hits += 1
            return json.loads(path.read_text(encoding="utf-8"))
        request = urllib.request.Request(
            f"{BASE_URL}/{endpoint}", headers={"User-Agent": UA, "Accept": "application/json"}
        )
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self.requests_made += 1
                path.write_text(json.dumps(payload), encoding="utf-8")
                if self.delay:
                    time.sleep(self.delay)
                return payload
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                last_error = exc
                time.sleep(1.5 * (attempt + 1))
        raise FetchError(f"{endpoint}: {type(last_error).__name__}: {last_error}")


def _core(registry, name: str | None, competition: str = FAMILY) -> str | None:
    resolved = registry.resolve(name, competition)
    if not resolved.team_id:
        return None
    return resolved.team_id.split(":", 1)[-1]


def _build_match_index(conn: sqlite3.Connection, registry) -> list[dict[str, Any]]:
    """Index des rencontres Premier League connues, pour rattacher les lignes."""
    rows = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff FROM matches"
    ).fetchall()
    rows += conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff FROM historical_matches"
    ).fetchall()
    index = []
    for row in rows:
        competition = str(row[1] or "")
        if "premier league" not in _slug(competition):
            continue
        if _slug(competition).startswith(("u18", "u21")):
            continue
        day = str(row[4] or "")[:10]
        if not day:
            continue
        index.append(
            {
                "id": row[0],
                "competition": competition,
                "home_team": row[2],
                "away_team": row[3],
                "kickoff": row[4],
                "day": day,
                "home_core": _core(registry, row[2]),
                "away_core": _core(registry, row[3]),
            }
        )
    return index


def _link_fixture(
    index: list[dict[str, Any]], day: str, home_core: str | None, away_core: str | None
) -> dict[str, Any] | None:
    """Rattachement exact (jour, équipes) ; tolère un décalage d'un jour (UTC)."""
    if not home_core or not away_core:
        return None
    target = datetime.strptime(day, "%Y-%m-%d").date()
    for shift in (0, -1, 1):
        candidate_day = (target + timedelta(days=shift)).isoformat()
        for row in index:
            if (
                row["day"] == candidate_day
                and row["home_core"] == home_core
                and row["away_core"] == away_core
            ):
                return row
    return None


def _ensure_memberships(
    conn: sqlite3.Connection, player_key: str, fpl_team_id: int, team_name: str, stamp: str
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO player_team_memberships"
        "(source, source_label, team_external_id, team_name, player_key, position,"
        " shirt_number, observed_at, raw_json, membership_status, is_current_confirmed) "
        "VALUES ('fpl', 'Fantasy Premier League public feed', ?, ?, ?, NULL, NULL, ?, ?, "
        "'current_fpl_roster', 1)",
        (str(fpl_team_id), team_name, player_key, stamp,
         _json({"fpl_team_id": fpl_team_id, "team_name": team_name, "observed_at": stamp})),
    )


def run(
    db: Path,
    *,
    cache_dir: Path,
    max_players: int,
    delay: float,
    refresh: bool,
    dry_run: bool,
    max_age_hours: float | None = None,
) -> dict[str, Any]:
    from backend.app.player_knowledge_fpl import (
        _save_player_history,
        _upsert_fpl_player,
    )
    from backend.app.v2.player_registry import PlayerRegistry
    from backend.app.v2.player_registry import link_memberships, sync_positions
    from backend.app.v2.team_registry import TeamRegistry
    from backend.app.v2.journal import fixture_key

    fetcher = Fetcher(cache_dir, delay=delay, refresh=refresh, max_age_hours=max_age_hours)
    conn = sqlite3.connect(db, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    run_id = str(uuid.uuid4())
    started = _now()
    # Provenance de la source elle-même (licence, fiabilité déclarée).
    conn.execute(
        "INSERT OR IGNORE INTO data_sources(source, kind, reliability, is_manual, licence_note, enabled) "
        "VALUES (?, 'player_stats', ?, 0, ?, 1)",
        (SOURCE, RELIABILITY,
         "Flux public Fantasy Premier League sans cle : donnees officielles du fournisseur, "
         "usage local d'analyse, aucune redistribution."),
    )
    conn.execute(
        "INSERT INTO ingestion_runs(run_id, source, started_at, status) VALUES (?,?,?, 'running')",
        (run_id, SOURCE, started),
    )
    conn.commit()

    bootstrap = fetcher.get("bootstrap-static/")
    fixtures_payload = fetcher.get("fixtures/")
    if not isinstance(bootstrap, dict) or not isinstance(fixtures_payload, list):
        raise FetchError("Réponse FPL inattendue (bootstrap/fixtures).")

    elements = bootstrap.get("elements") or []
    teams = bootstrap.get("teams") or []
    element_types = bootstrap.get("element_types") or []
    events = bootstrap.get("events") or []

    team_by_id = {int(t["id"]): str(t.get("name") or "") for t in teams}
    position_by_id = {
        int(t["id"]): str(t.get("singular_name") or "") for t in element_types
    }
    # Saison courante au sens FPL (année de début, ex. 2026 pour 2026/27).
    current_season = None
    for event in events:
        if event.get("is_current") and event.get("deadline_time"):
            current_season = int(str(event["deadline_time"])[:4])
            break
    if current_season is None:
        today = datetime.now(timezone.utc)
        current_season = today.year if today.month >= 7 else today.year - 1

    fixtures_by_id = {
        int(item["id"]): item for item in fixtures_payload if str(item.get("id", "")).isdigit()
    }

    registry = TeamRegistry.from_db(conn)
    team_link: dict[int, str | None] = {}
    unresolved_teams = []
    for fpl_id, name in team_by_id.items():
        resolved = registry.resolve(name, FAMILY)
        team_link[fpl_id] = resolved.team_id
        if not resolved.team_id:
            unresolved_teams.append({"fpl_team_id": fpl_id, "name": name, "method": resolved.method})

    match_index = _build_match_index(conn, registry)

    summary: dict[str, Any] = {
        "run_id": run_id,
        "source": SOURCE,
        "competition": COMPETITION_NAME,
        "season_start_year": current_season,
        "elements_available": len(elements),
        "players_processed": 0,
        "histories_fetched": 0,
        "history_rows_written": 0,
        "players_with_rows": 0,
        "rows_linked_to_match": 0,
        "rows_without_match": 0,
        "players_linked_to_team": 0,
        "unresolved_teams": unresolved_teams,
        "errors": [],
        "requests_made": 0,
        "cache_hits": 0,
    }

    selected = elements if max_players <= 0 else elements[:max_players]
    written_players: set[str] = set()
    for position, item in enumerate(selected, start=1):
        fpl_id = int(item.get("id") or 0)
        if fpl_id <= 0:
            continue
        player_key = _upsert_fpl_player(conn, item, position_by_id)
        if not player_key:
            summary["errors"].append(f"profil non créé pour l'élément {fpl_id}")
            continue
        summary["players_processed"] += 1
        summary["players_linked_to_team"] += 1

        fpl_team_id = int(item.get("team") or 0)
        team_name = team_by_id.get(fpl_team_id, "")
        canonical_team = team_link.get(fpl_team_id)
        if canonical_team:
            conn.execute(
                "UPDATE players SET canonical_team_id=? WHERE player_key=? "
                "AND (canonical_team_id IS NULL OR canonical_team_id='')",
                (canonical_team, player_key),
            )
        _ensure_memberships(conn, player_key, fpl_team_id, team_name, _now())

        summary["players_with_rows"] += 0  # incrémenté après écriture réelle
        try:
            history = fetcher.get(f"element-summary/{fpl_id}/")
            if not isinstance(history, dict):
                raise FetchError("element-summary non objet")
            summary["histories_fetched"] += 1
        except FetchError as exc:
            summary["errors"].append(f"element-summary {fpl_id}: {exc}")
            continue

        if dry_run:
            continue

        before = conn.total_changes
        saved, _appearances, _past = _save_player_history(
            conn,
            player_key=player_key,
            fpl_id=fpl_id,
            history_payload=history,
            fixture_by_id=fixtures_by_id,
            team_by_id=team_by_id,
            current_season=current_season,
        )
        summary["history_rows_written"] += saved
        written_players.add(player_key)

        # Provenance et rattachement à la rencontre réelle.
        for record in history.get("history") or []:
            if not isinstance(record, dict):
                continue
            try:
                fixture = fixtures_by_id.get(int(record.get("fixture")))
            except (TypeError, ValueError):
                continue
            if not fixture:
                continue
            kickoff = str(record.get("kickoff_time") or fixture.get("kickoff_time") or "")
            home_fpl = int(fixture.get("team_h") or 0)
            away_fpl = int(fixture.get("team_a") or 0)
            home_core = (team_link.get(home_fpl) or "").split(":", 1)[-1] or None
            away_core = (team_link.get(away_fpl) or "").split(":", 1)[-1] or None
            linked = _link_fixture(match_index, kickoff[:10], home_core, away_core)
            key = None
            if linked:
                key = fixture_key(
                    {
                        "competition": linked["competition"],
                        "home_team": linked["home_team"],
                        "away_team": linked["away_team"],
                        "kickoff": linked["kickoff"],
                    }
                )
                summary["rows_linked_to_match"] += 1
            else:
                summary["rows_without_match"] += 1
            conn.execute(
                "UPDATE player_match_stats SET fixture_key=?, observed_at=?, reliability=? "
                "WHERE source='fpl' AND fixture_external_id=? AND player_key=?",
                (key, _now(), RELIABILITY, f"fpl:{fixture.get('id')}", player_key),
            )

        if position % 50 == 0:
            conn.commit()
            print(f"  ... {position}/{len(selected)} joueurs", flush=True)

    if not dry_run:
        sync_positions(conn)
        link_memberships(conn, PlayerRegistry.from_db(conn))
        conn.commit()

    summary["players_with_rows"] = len(written_players)
    summary["requests_made"] = fetcher.requests_made
    summary["cache_hits"] = fetcher.cache_hits
    summary["finished_at"] = _now()

    conn.execute(
        "UPDATE ingestion_runs SET finished_at=?, status=?, records_seen=?, records_accepted=?, "
        "records_rejected=?, rejection_reasons=?, api_calls=? WHERE run_id=?",
        (
            summary["finished_at"],
            "success" if not summary["errors"] else "partial",
            len(elements),
            summary["histories_fetched"],
            len(elements) - summary["histories_fetched"],
            _json({"errors": summary["errors"][:20]}),
            fetcher.requests_made,
            run_id,
        ),
    )
    conn.execute(
        "INSERT INTO player_sync_runs(run_id, source, started_at, finished_at, status, "
        "fixtures_scanned, teams_seen, squads_fetched, players_seen, match_stats_fetched, "
        "api_requests_used, details_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            run_id, SOURCE, started, summary["finished_at"],
            "success" if not summary["errors"] else "partial",
            len(fixtures_by_id), len(team_by_id), len(team_by_id),
            summary["players_processed"], summary["history_rows_written"],
            fetcher.requests_made, _json(summary),
        ),
    )
    conn.execute(
        "INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json) "
        "VALUES ('fpl', 'bulk_history', ?, ?, ?) "
        "ON CONFLICT(source, job_key) DO UPDATE SET last_success_at=excluded.last_success_at, "
        "last_status=excluded.last_status, details_json=excluded.details_json",
        (summary["finished_at"], "success" if not summary["errors"] else "partial", _json(summary)),
    )
    conn.commit()
    conn.close()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    parser.add_argument("--max-players", type=int, default=0,
                        help="0 = tous les joueurs exposés par le fournisseur")
    parser.add_argument("--delay", type=float, default=0.12)
    parser.add_argument("--refresh", action="store_true", help="ignorer le cache disque")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-age-hours", type=float, default=None,
                        help="réutiliser le cache disque seulement s'il est plus récent")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    summary = run(
        Path(args.db),
        cache_dir=Path(args.cache_dir),
        max_players=args.max_players,
        delay=args.delay,
        refresh=args.refresh,
        dry_run=args.dry_run,
        max_age_hours=args.max_age_hours,
    )
    target = (
        Path(args.output)
        if args.output
        else Path("reports") / f"matchiq_v2_player_import_{datetime.now():%Y%m%d_%H%M%S}"
    )
    target.mkdir(parents=True, exist_ok=True)
    (target / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "unresolved_teams"}, indent=1, ensure_ascii=False))
    print(json.dumps(summary.get("unresolved_teams"), ensure_ascii=False))
    print(f"sortie : {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
