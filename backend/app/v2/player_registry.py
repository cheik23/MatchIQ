"""Référentiel canonique des joueurs.

S'appuie sur les tables existantes (`players`, `player_external_ids`,
`player_team_memberships`) et ajoute : alias, poste normalisé, appartenance
datée. Aucun joueur n'est créé à partir d'une simple ressemblance de nom :
seul un identifiant fournisseur explicite ou un alias manuel fait foi.
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from backend.app.v2.schema import normalize_key

POSITION_GROUPS = {
    "GK": "goalkeeper", "G": "goalkeeper", "GOALKEEPER": "goalkeeper",
    "DEF": "defender", "D": "defender", "DF": "defender",
    "CB": "defender", "LB": "defender", "RB": "defender",
    "MID": "midfielder", "M": "midfielder", "MF": "midfielder",
    "DM": "midfielder", "CM": "midfielder", "AM": "midfielder",
    "FWD": "attacker", "F": "attacker", "FW": "attacker",
    "ST": "attacker", "CF": "attacker", "LW": "attacker", "RW": "attacker",
    # Libellés complets (FPL : Goalkeeper/Defender/Midfielder/Forward).
    "FORWARD": "attacker", "ATTACKER": "attacker", "STRIKER": "attacker",
    "WINGER": "attacker", "CENTRE FORWARD": "attacker", "CENTER FORWARD": "attacker",
    "SECOND STRIKER": "attacker", "LEFT WINGER": "attacker", "RIGHT WINGER": "attacker",
    "GOALKEEPER": "goalkeeper", "KEEPER": "goalkeeper",
    "CENTRE BACK": "defender", "CENTER BACK": "defender",
    "FULL BACK": "defender", "WING BACK": "defender", "WINGBACK": "defender",
    "CENTRAL DEFENDER": "defender", "LEFT BACK": "defender", "RIGHT BACK": "defender",
    "MIDFIELDER": "midfielder", "CENTRAL MIDFIELD": "midfielder",
    "DEFENSIVE MIDFIELD": "midfielder", "ATTACKING MIDFIELD": "midfielder",
    "CENTRE MIDFIELD": "midfielder", "CENTER MIDFIELD": "midfielder",
}

# Libellés FPL (1=GK, 2=DEF, 3=MID, 4=FWD) et variantes API-Football.
_NUMERIC_GROUPS = {"1": "goalkeeper", "2": "defender", "3": "midfielder", "4": "attacker"}


def position_group(value: Any) -> str | None:
    """Normalise un poste. Retourne None si le poste est inconnu."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw in _NUMERIC_GROUPS:
        return _NUMERIC_GROUPS[raw]
    key = re.sub(r"[^A-Za-z]", "", raw).upper()
    if key in POSITION_GROUPS:
        return POSITION_GROUPS[key]
    upper = raw.upper()
    for token, group in POSITION_GROUPS.items():
        if len(token) > 2 and token in upper:
            return group
    return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PlayerResolution:
    player_key: str | None
    display_name: str | None
    method: str
    confidence: float
    ambiguous: bool = False


class PlayerRegistry:
    def __init__(self) -> None:
        self._aliases: dict[str, tuple[str, str]] = {}
        self._names: dict[str, list[tuple[str, str]]] = {}
        self._positions: dict[str, str | None] = {}
        self._teams: dict[str, str | None] = {}
        self.loaded = False

    @classmethod
    def from_db(cls, conn: sqlite3.Connection) -> "PlayerRegistry":
        registry = cls()
        registry.load(conn)
        return registry

    def load(self, conn: sqlite3.Connection) -> "PlayerRegistry":
        self._aliases.clear()
        self._names.clear()
        self._positions.clear()
        self._teams.clear()
        for row in conn.execute(
            "SELECT player_key, display_name, position, canonical_team_id FROM players"
        ):
            name = row["display_name"]
            self._names.setdefault(normalize_key(name), []).append(
                (row["player_key"], name)
            )
            self._positions[row["player_key"]] = position_group(row["position"])
            self._teams[row["player_key"]] = row["canonical_team_id"]
        for row in conn.execute(
            "SELECT alias_key, player_key FROM player_aliases"
        ):
            canonical = self._names.get(normalize_key(row["player_key"]), [])
            display = canonical[0][1] if canonical else row["player_key"]
            self._aliases[row["alias_key"]] = (row["player_key"], display)
        self.loaded = True
        return self

    def resolve(self, name: str | None) -> PlayerResolution:
        key = normalize_key(name)
        if not key:
            return PlayerResolution(None, None, "empty_name", 0.0)
        hit = self._aliases.get(key)
        if hit:
            return PlayerResolution(hit[0], hit[1], "alias", 1.0)
        candidates = self._names.get(key, [])
        if len(candidates) == 1:
            return PlayerResolution(candidates[0][0], candidates[0][1], "display_name", 0.8)
        if len(candidates) > 1:
            # Homonymes : aucune fusion automatique, revue humaine requise.
            return PlayerResolution(None, None, "ambiguous_name", 0.0, ambiguous=True)
        return PlayerResolution(None, None, "unresolved", 0.0)

    def position_of(self, player_key: str) -> str | None:
        return self._positions.get(player_key)

    def team_of(self, player_key: str) -> str | None:
        return self._teams.get(player_key)


def sync_positions(conn: sqlite3.Connection) -> dict[str, int]:
    """Renseigne `position_group`/`primary_position` depuis le poste existant.

    Ne devine aucun poste : un poste absent reste absent.
    """
    stats = {"updated": 0, "unknown": 0, "already_ok": 0}
    rows = conn.execute(
        "SELECT player_key, position, position_group, primary_position FROM players"
    ).fetchall()
    for row in rows:
        group = position_group(row["position"])
        if group is None:
            if row["position"] is None:
                stats["unknown"] += 1
            continue
        if row["position_group"] == group and row["primary_position"]:
            stats["already_ok"] += 1
            continue
        conn.execute(
            "UPDATE players SET position_group=?, primary_position=COALESCE(primary_position, ?) "
            "WHERE player_key=?",
            (group, str(row["position"]).strip(), row["player_key"]),
        )
        stats["updated"] += 1
    conn.commit()
    return stats


def link_memberships(conn: sqlite3.Connection, registry: PlayerRegistry | None = None) -> dict[str, int]:
    """Crée l'historique d'appartenance depuis `player_team_memberships`.

    Les associations `unverified_association` restent marquées `unverified` :
    elles ne peuvent pas servir à affirmer qu'un joueur appartient à un club.
    """
    registry = registry or PlayerRegistry.from_db(conn)
    from backend.app.v2.team_registry import registry_for

    teams = registry_for(conn)
    stats = {"linked": 0, "unresolved_team": 0, "skipped": 0}
    rows = conn.execute(
        "SELECT player_key, team_name, observed_at, membership_status, source "
        "FROM player_team_memberships"
    ).fetchall()
    for row in rows:
        team = teams.resolve(row["team_name"])
        if not team.resolved:
            stats["unresolved_team"] += 1
            teams.enqueue_unresolved(
                conn, row["team_name"], row["source"] or "membership",
                "membership_team_unresolved", _now(),
            )
            continue
        # Statuts officiels observés : `current_fpl_roster` provient d'un
        # effectif FPL courant (confirmé) ; `unverified_association` reste
        # explicitement non vérifié.
        raw_status = str(row["membership_status"] or "")
        confidence = (
            "confirmed"
            if raw_status in {"current_fpl_roster", "confirmed", "official_squad"}
            or "confirmed" in raw_status
            else "unverified"
        )
        observed = str(row["observed_at"] or "")[:10]
        if not observed:
            stats["skipped"] += 1
            continue
        cursor = conn.execute(
            "INSERT OR IGNORE INTO player_team_history"
            "(player_key, team_id, from_date, to_date, source, confidence, observed_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (row["player_key"], team.team_id, observed, None,
             row["source"] or "membership", confidence, row["observed_at"]),
        )
        if cursor.rowcount:
            stats["linked"] += 1
        if confidence == "confirmed":
            conn.execute(
                "UPDATE players SET canonical_team_id=? "
                "WHERE player_key=? AND (canonical_team_id IS NULL OR canonical_team_id='')",
                (team.team_id, row["player_key"]),
            )
    conn.commit()
    return stats


def player_coverage(conn: sqlite3.Connection) -> dict[str, Any]:
    """Mesure réelle de la couverture des données joueurs. Aucune estimation."""
    total = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    with_stats = conn.execute(
        "SELECT COUNT(DISTINCT player_key) FROM player_match_stats"
    ).fetchone()[0]
    with_season = conn.execute(
        "SELECT COUNT(DISTINCT player_key) FROM player_season_stats"
    ).fetchone()[0]
    with_position = conn.execute(
        "SELECT COUNT(*) FROM players WHERE position IS NOT NULL AND TRIM(position) <> ''"
    ).fetchone()[0]
    with_group = conn.execute(
        "SELECT COUNT(*) FROM players WHERE position_group IS NOT NULL"
    ).fetchone()[0]
    with_team = conn.execute(
        "SELECT COUNT(*) FROM players WHERE canonical_team_id IS NOT NULL AND canonical_team_id <> ''"
    ).fetchone()[0]
    match_rows = conn.execute("SELECT COUNT(*) FROM player_match_stats").fetchone()[0]
    # Deux populations distinctes, auparavant confondues : les rencontres
    # réellement rattachées à un match MatchIQ (fixture_key) et les agrégats
    # FPL par journée, qui n'ont aucune correspondance de rencontre et ne
    # doivent pas gonfler la couverture par match.
    fixtures_with_stats = conn.execute(
        "SELECT COUNT(DISTINCT fixture_key) FROM player_match_stats "
        "WHERE fixture_key IS NOT NULL AND fixture_key <> ''"
    ).fetchone()[0]
    unresolved_gameweeks = conn.execute(
        "SELECT COUNT(DISTINCT fixture_external_id) FROM player_match_stats "
        "WHERE fixture_key IS NULL OR fixture_key = ''"
    ).fetchone()[0]
    rows_without_fixture = conn.execute(
        "SELECT COUNT(*) FROM player_match_stats "
        "WHERE fixture_key IS NULL OR fixture_key = ''"
    ).fetchone()[0]
    minutes = conn.execute(
        "SELECT COUNT(*) FROM player_match_stats WHERE stats_json LIKE '%minutes%'"
    ).fetchone()[0]
    return {
        "players_total": total,
        "players_with_match_stats": with_stats,
        "players_with_season_stats": with_season,
        "players_without_any_stats": total - max(with_stats, with_season),
        "players_with_position": with_position,
        "players_with_position_group": with_group,
        "players_with_team": with_team,
        "player_match_stat_rows": match_rows,
        "fixtures_with_player_stats": fixtures_with_stats,
        "unresolved_gameweek_aggregates": unresolved_gameweeks,
        "player_stat_rows_without_fixture": rows_without_fixture,
        "rows_with_minutes_field": minutes,
        "coverage_ratio": round(with_stats / total, 4) if total else 0.0,
    }


def duplicate_candidates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Liste les noms normalisés portés par plusieurs `player_key`."""
    from collections import defaultdict

    buckets: dict[str, list[str]] = defaultdict(list)
    for row in conn.execute("SELECT player_key, display_name FROM players"):
        buckets[normalize_key(row["display_name"])].append(row["player_key"])
    return [
        {"normalized_name": key, "player_keys": keys}
        for key, keys in sorted(buckets.items())
        if len(keys) > 1
    ]
