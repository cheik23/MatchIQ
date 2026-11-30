"""Rapport de couverture des données individuelles (aucune estimation).

Produit `reports/matchiq_v2_player_coverage_*/` avec :
- `coverage.json` : couverture complète (joueur, équipe, compétition, saison) ;
- `coverage.md` : synthèse lisible.

Mesures :
- volume réel de lignes statistiques par source et par compétition/saison ;
- joueurs avec statistiques, avec minutes, avec xG, reliés à une équipe ;
- pour chaque équipe : nombre de joueurs évaluables (contribution mesurable) ;
- pour les matchs récents : part des rencontres où les deux équipes ont au
  moins 11 joueurs évaluables (condition du mode `individual_collective`).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.v2.db import connect


def _pct(part: int, total: int) -> float | None:
    return round(100.0 * part / total, 2) if total else None


def build_report(db: Path, *, days: int = 150) -> dict:
    from backend.app.v2.player_intelligence import build_profile, team_pool
    from backend.app.v2.team_registry import TeamRegistry

    conn = connect(db)
    conn.row_factory = sqlite3.Row

    sources = [
        dict(r) for r in conn.execute(
            "SELECT source, COUNT(*) rows, COUNT(DISTINCT player_key) players, "
            "COUNT(DISTINCT fixture_external_id) fixtures, MIN(fixture_date) first, "
            "MAX(fixture_date) last FROM player_match_stats GROUP BY source"
        )
    ]
    seasons = [
        dict(r) for r in conn.execute(
            "SELECT source, competition_name, season, COUNT(*) rows, "
            "COUNT(DISTINCT player_key) players, COUNT(DISTINCT fixture_external_id) fixtures "
            "FROM player_match_stats GROUP BY 1,2,3 ORDER BY rows DESC"
        )
    ]
    totals = {
        "players": conn.execute("SELECT COUNT(*) FROM players").fetchone()[0],
        "players_with_match_stats": conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_match_stats"
        ).fetchone()[0],
        "players_with_season_stats": conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_season_stats"
        ).fetchone()[0],
        "players_with_minutes": conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_match_stats "
            "WHERE stats_json LIKE '%\"minutes\"%'"
        ).fetchone()[0],
        "players_with_xg": conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_match_stats "
            "WHERE stats_json LIKE '%expected_goals%'"
        ).fetchone()[0],
        "players_linked_to_team": conn.execute(
            "SELECT COUNT(*) FROM players WHERE length(coalesce(canonical_team_id,''))>0"
        ).fetchone()[0],
        "match_stat_rows": conn.execute("SELECT COUNT(*) FROM player_match_stats").fetchone()[0],
        "rows_linked_to_fixture": conn.execute(
            "SELECT COUNT(*) FROM player_match_stats WHERE fixture_key IS NOT NULL "
            "AND fixture_key <> 'None'"
        ).fetchone()[0],
        "player_ratings": conn.execute("SELECT COUNT(*) FROM player_ratings").fetchone()[0],
        "lineups": conn.execute("SELECT COUNT(*) FROM lineups").fetchone()[0],
        "availability_events": conn.execute("SELECT COUNT(*) FROM availability_events").fetchone()[0],
    }
    totals["players_without_any_stats"] = (
        totals["players"] - max(totals["players_with_match_stats"], totals["players_with_season_stats"])
    )

    team_rows = [
        dict(r) for r in conn.execute(
            "SELECT p.canonical_team_id team_id, COUNT(DISTINCT p.player_key) players, "
            "COUNT(DISTINCT s.player_key) players_with_stats, "
            "SUM(CASE WHEN s.stats_json LIKE '%expected_goals%' THEN 1 ELSE 0 END) rows_with_xg "
            "FROM players p LEFT JOIN player_match_stats s ON s.player_key = p.player_key "
            "WHERE length(coalesce(p.canonical_team_id,''))>0 GROUP BY 1 ORDER BY 2 DESC"
        )
    ]

    player_rows = [
        dict(r) for r in conn.execute(
            "SELECT s.player_key, p.display_name, p.position_group, p.canonical_team_id, "
            "COUNT(*) rows, SUM(CASE WHEN s.stats_json LIKE '%\"minutes\"%' THEN 1 ELSE 0 END) rows_with_minutes "
            "FROM player_match_stats s LEFT JOIN players p ON p.player_key = s.player_key "
            "GROUP BY 1 ORDER BY rows DESC"
        )
    ]

    # Préparation à la fusion : équipes ayant au moins 11 joueurs évaluables.
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    teams = {
        r[0] for r in conn.execute(
            "SELECT DISTINCT canonical_team_id FROM players "
            "WHERE length(coalesce(canonical_team_id,''))>0"
        )
    }
    pools: dict[tuple[str, str], int] = {}

    def pool_size(team_id: str, month_key: str) -> int:
        """Joueurs évaluables au premier jour du mois de la rencontre."""
        key = (team_id, month_key)
        if key not in pools:
            pool = team_pool(conn, team_id, f"{month_key}-01T00:00:00+00:00")
            pools[key] = sum(1 for p in pool if p.contribution is not None)
        return pools[key]

    latest_pool = {team_id: pool_size(team_id, month) for team_id in teams}

    registry = TeamRegistry.from_db(conn)
    since = (now - timedelta(days=days)).isoformat()
    recent = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff FROM historical_matches "
        "WHERE kickoff >= ? ORDER BY kickoff",
        (since,),
    ).fetchall()
    matches = []
    ready_teams = 0
    for row in recent:
        # Seules les rencontres dont les deux équipes ont réellement un effectif
        # suivi entrent dans le dénominateur : sinon le ratio n'aurait aucun sens.
        from backend.app.prediction_engine import _competition_family

        family = _competition_family(row["competition"])
        home = registry.resolve(row["home_team"], family)
        away = registry.resolve(row["away_team"], family)
        if not home.team_id or not away.team_id:
            continue
        if home.team_id not in latest_pool or away.team_id not in latest_pool:
            continue
        month_key = str(row["kickoff"])[:7]
        h = pool_size(home.team_id, month_key)
        a = pool_size(away.team_id, month_key)
        ready = h >= 11 and a >= 11
        ready_teams += int(ready)
        matches.append({
            "kickoff": row["kickoff"], "home": row["home_team"], "away": row["away_team"],
            "home_evaluated": h, "away_evaluated": a, "fusion_ready": ready,
        })

    report = {
        "generated_at": now.isoformat(),
        "database": str(db),
        "totals": totals,
        "sources": sources,
        "by_competition_season": seasons,
        "teams": team_rows,
        "players": player_rows,
        "fusion_readiness": {
            "window_days": days,
            "matches_checked": len(matches),
            "matches_with_11_players_both_sides": ready_teams,
            "ratio_percent": _pct(ready_teams, len(matches)),
            "teams_with_11_evaluated": sum(1 for v in latest_pool.values() if v >= 11),
            "teams_checked": len(latest_pool),
            "detail": matches,
        },
        "import_runs": [
            dict(r) for r in conn.execute(
                "SELECT source, started_at, finished_at, status, records_seen, "
                "records_accepted, api_calls FROM ingestion_runs ORDER BY started_at DESC LIMIT 10"
            )
        ],
    }
    conn.close()
    return report


def to_markdown(report: dict) -> str:
    t = report["totals"]
    lines = [
        "# MatchIQ — couverture des données individuelles",
        "",
        f"Généré le {report['generated_at']} depuis `{report['database']}`.",
        "",
        "## Volumes réels",
        "",
        "| Indicateur | Valeur |",
        "|---|---|",
        f"| Lignes `player_match_stats` | **{t['match_stat_rows']}** |",
        f"| Lignes rattachées à une rencontre connue | {t['rows_linked_to_fixture']} |",
        f"| Joueurs connus | {t['players']} |",
        f"| Joueurs avec statistiques de match | {t['players_with_match_stats']} |",
        f"| dont avec minutes | {t['players_with_minutes']} |",
        f"| dont avec xG | {t['players_with_xg']} |",
        f"| Joueurs sans aucune statistique | {t['players_without_any_stats']} |",
        f"| Joueurs reliés à une équipe | {t['players_linked_to_team']} |",
        f"| Profils persistés (`player_ratings`) | {t['player_ratings']} |",
        f"| Compositions confirmées (`lineups`) | {t['lineups']} |",
        f"| Événements de disponibilité | {t['availability_events']} |",
        "",
        "## Par source",
        "",
        "| Source | Lignes | Joueurs | Rencontres | Première | Dernière |",
        "|---|---|---|---|---|---|",
    ]
    for row in report["sources"]:
        lines.append(
            f"| {row['source']} | {row['rows']} | {row['players']} | {row['fixtures']} | "
            f"{str(row['first'])[:10]} | {str(row['last'])[:10]} |"
        )
    lines += ["", "## Par compétition et saison", "",
              "| Source | Compétition | Saison | Lignes | Joueurs | Rencontres |",
              "|---|---|---|---|---|---|"]
    for row in report["by_competition_season"]:
        lines.append(
            f"| {row['source']} | {row['competition_name']} | {row['season']} | {row['rows']} | "
            f"{row['players']} | {row['fixtures']} |"
        )
    fr = report["fusion_readiness"]
    lines += [
        "",
        "## Préparation à la fusion",
        "",
        f"- Fenêtre analysée : {fr['window_days']} jours, {fr['matches_checked']} rencontres.",
        f"- Rencontres où **les deux** équipes ont ≥ 11 joueurs évaluables : "
        f"**{fr['matches_with_11_players_both_sides']}** ({fr['ratio_percent']} %).",
        f"- Équipes avec ≥ 11 joueurs évaluables : {fr['teams_with_11_evaluated']} / {fr['teams_checked']}.",
        "",
        "## Limites explicites",
        "",
        "- Aucune donnée n'est inventée : un champ absent du fournisseur reste absent.",
        "- Les compositions officielles avant coup d'envoi ne sont pas fournies par les sources "
        "gratuites utilisées : `lineups` reste vide, le XI est *probable* (titularisations récentes).",
        "- Les blessures/suspensions ne sont pas disponibles sans source dédiée : "
        "`availability_events` reste vide.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    db = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("backend/matchiq.sqlite3")
    report = build_report(db)
    target = Path("reports") / f"matchiq_v2_player_coverage_{datetime.now():%Y%m%d_%H%M%S}"
    target.mkdir(parents=True, exist_ok=True)
    (target / "coverage.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    (target / "coverage.md").write_text(to_markdown(report), encoding="utf-8")
    print(json.dumps({
        "totals": report["totals"],
        "fusion_readiness": {k: v for k, v in report["fusion_readiness"].items() if k != "detail"},
        "output": str(target),
    }, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
