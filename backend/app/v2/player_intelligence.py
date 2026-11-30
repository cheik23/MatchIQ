"""Intelligence individuelle (L3a) : évaluation des joueurs sur données réelles.

Principes (aucune statistique inventée) :
- tout est ramené au temps de jeu réel (par 90 minutes), jamais au match joué ;
- une apparition à 0 minute n'est pas un match joué, mais elle compte dans le
  taux de titularisation (un remplaçant entré 5 minutes n'a pas démarré) ;
- lissage bayésien vers un prior de poste mesuré sur la base : un joueur à 90
  minutes ne peut pas avoir la même influence qu'un titulaire à 1 800 minutes ;
- un champ absent reste `None` : il n'est jamais remplacé par une valeur
  plausible ;
- incertitude explicite : plus l'échantillon est petit, plus elle est grande.

Indicateurs produits :
- fenêtres de forme 3 / 5 / 10 matchs et saison (minutes, matchs, totaux) ;
- minutes, titularisations, taux de titularisation, continuité ;
- statistiques offensives et défensives par 90 ;
- évaluation adaptée au poste (percentile mesuré dans le groupe de poste) ;
- régularité (écart-type de la contribution, stabilité du temps de jeu) ;
- niveau des adversaires (points/match de l'adversaire avant la rencontre) ;
- fiabilité de l'échantillon et incertitude associée.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.app.v3.temporal import (
    match_end,
    parse_ts,
    player_stat_availability,
    player_stat_sql_guard,
    select_available_player_stats,
)

from backend.app.v2.player_registry import position_group

MODEL_VERSION = "player-v2.1"

WINDOWS = (3, 5, 10)

# Force du lissage par poste (en matchs complets).
SHRINKAGE = {"goalkeeper": 15.0, "defender": 15.0, "midfielder": 12.0, "attacker": 9.0}

OFFENSIVE = ("goals", "assists", "xg", "xa", "shots", "shots_on_target", "key_passes")
DEFENSIVE = (
    "tackles", "interceptions", "duels_won", "aerials_won", "clearances",
    "recoveries", "defensive_contribution", "saves", "clean_sheets",
    "goals_conceded", "expected_goals_conceded",
)

_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "minutes": ("minutes", "minutes_played", "min", "time_played", "games_minutes"),
    "starts": ("starts", "games_starts", "started"),
    "goals": ("goals", "goals_scored", "buts", "goals_total"),
    "assists": ("assists", "goal_assist", "passes_assist", "passes_decisives"),
    "xg": ("xg", "expected_goals", "expected_goals_per_90"),
    "xa": ("xa", "expected_assists"),
    "shots": ("shots", "total_shots", "shots_total", "tirs"),
    "shots_on_target": ("shots_on_target", "shots_on_goal", "shots_target", "tirs_cadres"),
    "key_passes": ("key_passes", "key_pass", "passes_key", "passes_clés"),
    "passes": ("passes", "total_passes", "passes_total"),
    "tackles": ("tackles", "tackles_total", "tacles"),
    "interceptions": ("interceptions", "interceptions_total"),
    "duels_won": ("duels_won", "duels_won_total", "duels_gagnes"),
    "aerials_won": ("aerials_won", "aerial_duels_won", "duels_aeriens_gagnes"),
    "clearances": ("clearances", "clearances_blocks_interceptions", "clearances_total"),
    "recoveries": ("recoveries", "recoveries_total", "ball_recoveries"),
    "defensive_contribution": ("defensive_contribution", "defensive_contributions"),
    "saves": ("saves", "saves_total", "arrets"),
    "goals_conceded": ("goals_conceded", "goals_conceded_total", "buts_encaisses"),
    "expected_goals_conceded": ("expected_goals_conceded", "xgc"),
    "cards_yellow": ("yellow_cards", "cards_yellow", "cartons_jaunes"),
    "cards_red": ("red_cards", "cards_red", "cartons_rouges"),
    "clean_sheets": ("clean_sheets", "clean_sheet"),
    "bonus": ("bonus", "bps"),
    "influence": ("influence",),
    "creativity": ("creativity",),
    "threat": ("threat",),
    "ict_index": ("ict_index",),
    "expected_goal_involvements": ("expected_goal_involvements", "xgi"),
    "total_points": ("total_points", "points"),
    "penalties_saved": ("penalties_saved",),
    "penalties_missed": ("penalties_missed",),
    "own_goals": ("own_goals",),
}


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _first(mapping: dict, keys: Iterable[str]) -> float | None:
    for key in keys:
        if key in mapping:
            value = _as_float(mapping[key])
            if value is not None:
                return value
    return None


def parse_stats(raw: str | dict | None) -> dict[str, float | None]:
    """Normalise un JSON de statistiques. Ne complète jamais un champ absent."""
    if isinstance(raw, str):
        try:
            payload = json.loads(raw or "{}")
        except (TypeError, ValueError):
            payload = {}
    elif isinstance(raw, dict):
        payload = raw
    else:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    # Certaines sources encapsulent les stats dans `stats` / `statistics`.
    for wrapper in ("stats", "statistics", "data"):
        inner = payload.get(wrapper)
        if isinstance(inner, dict):
            payload = {**payload, **inner}
    flat = {str(k).strip().casefold(): v for k, v in payload.items()}
    return {name: _first(flat, keys) for name, keys in _METRIC_ALIASES.items()}


@dataclass
class WindowStats:
    matches: int = 0
    minutes: int = 0
    starts: int = 0
    totals: dict[str, float] = field(default_factory=dict)

    def per90(self, metric: str) -> float | None:
        if self.minutes <= 0:
            return None
        value = self.totals.get(metric)
        if value is None:
            return None
        return value * 90.0 / self.minutes

    def as_dict(self) -> dict[str, Any]:
        return {
            "matches": self.matches,
            "minutes": self.minutes,
            "starts": self.starts,
            "per90": {
                metric: (round(value, 4) if value is not None else None)
                for metric, value in (
                    (m, self.per90(m)) for m in OFFENSIVE + DEFENSIVE
                )
            },
        }


@dataclass
class PlayerProfile:
    player_key: str
    display_name: str | None
    position_group: str | None
    team_id: str | None
    as_of: str
    windows: dict[int | str, WindowStats]
    season: WindowStats
    per90: dict[str, float | None]
    contribution: float | None
    reliability: float
    uncertainty: float
    regularity: dict[str, float | None]
    minutes_stability: float | None
    availability: str
    start_probability: float | None
    coverage: dict[str, Any]
    rating: float | None = None
    offensive: dict[str, float | None] = field(default_factory=dict)
    defensive: dict[str, float | None] = field(default_factory=dict)
    start_rate: float | None = None
    opponent_strength_mean: float | None = None
    recent_minutes_mean: float | None = None
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def expected_minutes(self) -> float:
        """Minutes attendues au prochain match (0 si indisponible)."""
        base = self.recent_minutes_mean if self.recent_minutes_mean is not None else 0.0
        probability = self.start_probability if self.start_probability is not None else 0.0
        factor = {"out": 0.0, "suspended": 0.0, "doubtful": 0.5}.get(self.availability, 1.0)
        return base * probability * factor

    def as_dict(self) -> dict[str, Any]:
        def _round(value: float | None) -> float | None:
            return round(value, 4) if value is not None else None

        return {
            "player_key": self.player_key,
            "display_name": self.display_name,
            "position_group": self.position_group,
            "team_id": self.team_id,
            "as_of": self.as_of,
            "minutes": self.season.minutes,
            "matches": self.season.matches,
            "starts": self.season.starts,
            "start_rate": _round(self.start_rate),
            "per90": {k: _round(v) for k, v in self.per90.items()},
            "offensive": {k: _round(v) for k, v in self.offensive.items()},
            "defensive": {k: _round(v) for k, v in self.defensive.items()},
            "rating": _round(self.rating),
            "contribution": _round(self.contribution),
            "reliability": round(self.reliability, 4),
            "uncertainty": round(self.uncertainty, 4),
            "regularity": {k: _round(v) for k, v in self.regularity.items()},
            "minutes_stability": _round(self.minutes_stability),
            "availability": self.availability,
            "start_probability": _round(self.start_probability),
            "expected_minutes": _round(self.expected_minutes),
            "opponent_strength_mean": _round(self.opponent_strength_mean),
            "windows": {str(k): w.as_dict() for k, w in self.windows.items()},
            "coverage": self.coverage,
            "quality": self.quality,
        }


def _load_rows(
    conn: sqlite3.Connection,
    player_key: str,
    as_of: str,
    audit: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Lignes de statistiques disponibles ET valides à l'instant ``as_of``.

    La date de la rencontre n'est pas une preuve : une ligne n'entre dans le
    profil que si sa collecte (``available_at``) précède la décision et si la
    rencontre était terminée à cet instant. Le pré-filtre SQL est grossier
    (jour) car la base mélange les formats ``Z`` et ``+00:00`` ; l'instant
    exact est appliqué en Python par :mod:`backend.app.v3.temporal`.
    """
    # Pas de pré-filtre SQL : le nombre de lignes d'un joueur est faible, et
    # l'audit doit pouvoir nommer la raison d'exclusion (futur, non collecté,
    # rencontre non terminée, disponibilité inconnue).
    table_columns = {
        str(info[1]) for info in conn.execute("PRAGMA table_info(player_match_stats)")
    }
    optional = [name for name in ("source", "reliability") if name in table_columns]
    selected = ", ".join(
        ["fixture_date", "competition_name", "stats_json", "team_name",
         "fixture_key", "observed_at", "captured_at", "raw_json", *optional]
    )
    rows = conn.execute(
        f"SELECT {selected} "
        "FROM player_match_stats WHERE player_key=? AND fixture_date IS NOT NULL "
        "ORDER BY fixture_date DESC",
        (player_key,),
    ).fetchall()
    counters: dict[str, int] = {}
    rows = select_available_player_stats(rows, as_of, audit=counters)
    if audit is not None:
        for key, value in counters.items():
            audit[key] = audit.get(key, 0) + value
    parsed = []
    for row in rows:
        stats = parse_stats(row["stats_json"])
        parsed.append(
            {
                "date": row["fixture_date"],
                "competition": row["competition_name"],
                "team_name": row["team_name"],
                "fixture_key": row["fixture_key"],
                "stats": stats,
                "source": row["source"] if "source" in row.keys() else None,
                "row_reliability": row["reliability"] if "reliability" in row.keys() else None,
                "available_at": player_stat_availability(row)["available_at"],
            }
        )
    return parsed


def _sum_window(rows: list[dict[str, Any]], limit: int | None) -> WindowStats:
    window = WindowStats()
    for row in rows[: limit] if limit else rows:
        minutes = row["stats"].get("minutes")
        if minutes is None or minutes <= 0:
            # Apparition à zéro minute : jamais comptée comme un match joué.
            continue
        window.matches += 1
        window.minutes += int(minutes)
        starts = row["stats"].get("starts")
        if starts is not None:
            window.starts += int(1 if starts >= 1 else 0)
        elif minutes >= 60:
            window.starts += 1
        for metric, value in row["stats"].items():
            if metric in {"minutes", "starts"} or value is None:
                continue
            window.totals[metric] = window.totals.get(metric, 0.0) + value
    return window


def _stdev(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


_PRIOR_CACHE: dict[tuple[str, str, str], float | None] = {}
_PRIOR_CACHE_CAP = 512


def _prior_for(
    group: str | None, conn: sqlite3.Connection, as_of: str
) -> float | None:
    """Prior de buts/90 par poste, mesuré sur les données disponibles à ``as_of``.

    Un prior calculé sur toute la table inclurait des rencontres postérieures à
    la prédiction : il est donc recalculé avec la même règle temporelle stricte.
    """
    if not group:
        return None
    key = (str(conn.execute("PRAGMA database_list").fetchone()[2]), group, as_of)
    if key in _PRIOR_CACHE:
        return _PRIOR_CACHE[key]
    guard_sql, guard_params = player_stat_sql_guard(as_of)
    rows = conn.execute(
        "SELECT s.stats_json, s.fixture_date, s.observed_at, s.captured_at, s.raw_json "
        "FROM player_match_stats s "
        "JOIN players p ON p.player_key = s.player_key "
        f"WHERE p.position_group=? AND {guard_sql}",
        (group, *guard_params),
    ).fetchall()
    rows = select_available_player_stats(rows, as_of)
    goals = minutes = 0.0
    for row in rows:
        stats = parse_stats(row["stats_json"])
        m = stats.get("minutes")
        if m is None or m <= 0:
            continue
        minutes += m
        goals += (stats.get("goals") or 0.0) + (stats.get("assists") or 0.0)
    value = goals * 90.0 / minutes if minutes >= 900 else None
    if len(_PRIOR_CACHE) >= _PRIOR_CACHE_CAP:
        _PRIOR_CACHE.pop(next(iter(_PRIOR_CACHE)))
    _PRIOR_CACHE[key] = value
    return value


_POSITION_DISTRIBUTION: dict[tuple[str, str, str], list[float]] = {}
_POSITION_DISTRIBUTION_CAP = 512


def _position_distribution(
    conn: sqlite3.Connection, group: str | None, as_of: str
) -> list[float]:
    """Distribution réelle des buts+passes/90 par poste, avant `as_of`.

    Calculée sur `player_match_stats` (donc uniquement sur des statistiques
    observées) ; les joueurs à moins de 450 minutes sont exclus du référentiel
    pour ne pas comparer un titulaire à une apparition isolée.
    """
    if not group:
        return []
    # La clé porte l'instant exact de décision : une clé journalière
    # réutiliserait une distribution calculée après l'instant demandé.
    key = (str(conn.execute("PRAGMA database_list").fetchone()[2]), group, as_of)
    cached = _POSITION_DISTRIBUTION.get(key)
    if cached is not None:
        return cached
    guard_sql, guard_params = player_stat_sql_guard(as_of)
    rows = conn.execute(
        "SELECT s.player_key, s.stats_json, s.fixture_date, s.observed_at, "
        "s.captured_at, s.raw_json FROM player_match_stats s "
        "JOIN players p ON p.player_key = s.player_key "
        "WHERE p.position_group=? AND s.fixture_date IS NOT NULL "
        f"AND {guard_sql}",
        (group, *guard_params),
    ).fetchall()
    rows = select_available_player_stats(rows, as_of)
    totals: dict[str, list[float]] = {}
    for row in rows:
        stats = parse_stats(row["stats_json"])
        minutes = stats.get("minutes") or 0
        if minutes <= 0:
            continue
        entry = totals.setdefault(row["player_key"], [0.0, 0.0])
        entry[0] += minutes
        entry[1] += (stats.get("goals") or 0.0) + (stats.get("assists") or 0.0)
    values = sorted(
        goals * 90.0 / minutes
        for minutes, goals in totals.values()
        if minutes >= 450
    )
    if len(_POSITION_DISTRIBUTION) >= _POSITION_DISTRIBUTION_CAP:
        _POSITION_DISTRIBUTION.pop(next(iter(_POSITION_DISTRIBUTION)))
    _POSITION_DISTRIBUTION[key] = values
    return values


def _position_percentile(
    conn: sqlite3.Connection, group: str | None, value: float | None, as_of: str
) -> float | None:
    """Percentile 0-100 de la contribution brute dans le groupe de poste."""
    if not group or value is None:
        return None
    values = _position_distribution(conn, group, as_of)
    if len(values) < 20:
        return None
    below = sum(1 for v in values if v < value)
    return round(100.0 * below / len(values), 1)


_OPP_CACHE: dict[tuple[str, str, str], dict[str, float]] = {}
_OPP_CACHE_CAP = 512


def _opponent_ppg(conn: sqlite3.Connection, family: str, as_of: str) -> dict[str, float]:
    """Points par match de chaque équipe avant l'instant `as_of`.

    La clé porte l'instant exact (et non le mois) : une table calculée après
    une rencontre ne peut pas être réutilisée pour une décision antérieure.
    Seules les rencontres terminées à `as_of` sont comptées.
    """
    key = (str(conn.execute("PRAGMA database_list").fetchone()[2]), family, as_of)
    if key in _OPP_CACHE:
        return _OPP_CACHE[key]
    from backend.app.v2.team_intelligence import _team_core

    cutoff = parse_ts(as_of)
    rows = conn.execute(
        "SELECT home_team, away_team, home_score, away_score, competition, kickoff "
        "FROM historical_matches "
        "WHERE kickoff < ? AND home_score IS NOT NULL AND away_score IS NOT NULL",
        (as_of,),
    ).fetchall()
    filtered = []
    for candidate in rows:
        end = match_end(candidate["kickoff"])
        if cutoff is not None and (end is None or end > cutoff):
            continue
        filtered.append(candidate)
    rows = filtered
    points: dict[str, list[int]] = {}
    for row in rows:
        from backend.app.prediction_engine import _competition_family

        if _competition_family(row["competition"]) != family:
            continue
        home = _team_core(conn, family, row["home_team"])
        away = _team_core(conn, family, row["away_team"])
        if not home or not away:
            continue
        if row["home_score"] > row["away_score"]:
            points.setdefault(home, []).append(3)
            points.setdefault(away, []).append(0)
        elif row["home_score"] < row["away_score"]:
            points.setdefault(home, []).append(0)
            points.setdefault(away, []).append(3)
        else:
            points.setdefault(home, []).append(1)
            points.setdefault(away, []).append(1)
    table = {team: sum(v) / len(v) for team, v in points.items() if v}
    if len(_OPP_CACHE) >= _OPP_CACHE_CAP:
        _OPP_CACHE.pop(next(iter(_OPP_CACHE)))
    _OPP_CACHE[key] = table
    return table


def availability_status(conn: sqlite3.Connection, player_key: str, as_of: str) -> str:
    row = conn.execute(
        "SELECT status FROM availability_events WHERE player_key=? AND observed_at < ? "
        "AND start_date <= ? AND (end_date IS NULL OR end_date >= ?) "
        "ORDER BY observed_at DESC LIMIT 1",
        (player_key, as_of, as_of[:10], as_of[:10]),
    ).fetchone()
    if row is None:
        return "unknown"
    return str(row["status"] or "unknown")


def start_probability(
    conn: sqlite3.Connection, player_key: str, as_of: str, team_id: str | None = None
) -> float | None:
    """Part de titularisations récentes (minutes >= 60), ou None si inconnue."""
    confirmed = conn.execute(
        "SELECT is_starter FROM lineups WHERE player_key=? AND observed_at < ? "
        "AND status='confirmed' ORDER BY observed_at DESC LIMIT 1",
        (player_key, as_of),
    ).fetchone()
    if confirmed is not None:
        return 1.0 if int(confirmed["is_starter"]) else 0.0

    guard_sql, guard_params = player_stat_sql_guard(as_of)
    rows = conn.execute(
        "SELECT stats_json, fixture_date, observed_at, captured_at, raw_json "
        "FROM player_match_stats WHERE player_key=? "
        f"AND fixture_date IS NOT NULL AND {guard_sql} "
        "ORDER BY fixture_date DESC",
        (player_key, *guard_params),
    ).fetchall()
    rows = select_available_player_stats(rows, as_of)[:10]
    seen = []
    for row in rows:
        stats = parse_stats(row["stats_json"])
        minutes = stats.get("minutes")
        if minutes is None:
            continue
        starts = stats.get("starts")
        seen.append(1.0 if (starts if starts is not None else minutes) >= 1 and minutes >= 45 else 0.0)
    if not seen:
        return None
    return sum(seen) / len(seen)


def build_profile(
    conn: sqlite3.Connection,
    player_key: str,
    as_of: str,
    *,
    competition: str | None = None,
) -> PlayerProfile | None:
    player = conn.execute(
        "SELECT player_key, display_name, position, position_group, canonical_team_id "
        "FROM players WHERE player_key=?",
        (player_key,),
    ).fetchone()
    if player is None:
        return None

    group = player["position_group"] or position_group(player["position"])
    availability_audit: dict[str, int] = {}
    rows = _load_rows(conn, player_key, as_of, audit=availability_audit)
    usable = [r for r in rows if (r["stats"].get("minutes") or 0) > 0]
    season = _sum_window(usable, None)
    windows: dict[int | str, WindowStats] = {n: _sum_window(usable, n) for n in WINDOWS}
    windows["season"] = season

    per90 = {
        metric: season.per90(metric) for metric in OFFENSIVE + DEFENSIVE
    }
    offensive = {metric: per90.get(metric) for metric in OFFENSIVE}
    defensive = {metric: per90.get(metric) for metric in DEFENSIVE}

    # Contribution en buts/90 : xG + xA quand la source les fournit, sinon
    # buts + passes (proxy explicitement signalé, jamais présenté comme du xG).
    proxy = True
    if per90.get("xg") is not None or per90.get("xa") is not None:
        contribution = (per90.get("xg") or 0.0) + (per90.get("xa") or 0.0)
        proxy = False
    elif per90.get("goals") is not None or per90.get("assists") is not None:
        contribution = (per90.get("goals") or 0.0) + (per90.get("assists") or 0.0)
    else:
        contribution = None

    k = SHRINKAGE.get(group or "", 12.0)
    n90 = season.minutes / 90.0
    reliability = n90 / (n90 + k) if n90 > 0 else 0.0
    prior = _prior_for(group, conn, as_of)
    raw_contribution = contribution
    if contribution is not None and prior is not None:
        contribution = (n90 * contribution + k * prior) / (n90 + k)
    uncertainty = (1.0 - reliability) * (prior if prior is not None else 1.0)

    # Régularité : dispersion de la contribution par 90 et du temps de jeu.
    per_match = []
    for row in usable:
        stats = row["stats"]
        minutes = stats.get("minutes") or 0
        value = (stats.get("goals") or 0.0) + (stats.get("assists") or 0.0)
        per_match.append(value * 90.0 / minutes)
    regularity = {
        "contribution_sd": _stdev(per_match),
        "minutes_sd": _stdev([float(r["stats"].get("minutes") or 0) for r in usable]),
        "minutes_mean": (sum(float(r["stats"].get("minutes") or 0) for r in usable) / len(usable))
        if usable else None,
        "appearance_rate": (len(usable) / len(rows)) if rows else None,
    }
    minutes_stability = None
    mean_minutes = regularity["minutes_mean"]
    if mean_minutes and regularity["minutes_sd"] is not None:
        minutes_stability = max(0.0, 1.0 - (regularity["minutes_sd"] / 90.0))

    recent_minutes_mean = None
    recent = [float(r["stats"].get("minutes") or 0) for r in rows[:5]]
    if recent:
        recent_minutes_mean = sum(recent) / len(recent)

    start_rate = None
    if season.matches:
        start_rate = season.starts / season.matches

    # Niveau des adversaires : points/match de l'adversaire avant la rencontre,
    # moyenné sur les 5 derniers matchs rattachés à une rencontre connue.
    opponent_strength = None
    linked = [r for r in rows if r["fixture_key"]][:5]
    if linked:
        from backend.app.v2.team_intelligence import _team_core

        family = None
        for row in linked:
            if row["competition"]:
                from backend.app.prediction_engine import _competition_family

                family = _competition_family(row["competition"])
                if family:
                    break
        if family:
            table = _opponent_ppg(conn, family, as_of)
            own = _team_core(conn, family, player["canonical_team_id"]) if player["canonical_team_id"] else None
            values = []
            for row in linked:
                match = conn.execute(
                    "SELECT home_team, away_team, competition, kickoff "
                    "FROM historical_matches "
                    "WHERE kickoff < ? AND home_score IS NOT NULL AND (home_team=? OR away_team=?) "
                    "ORDER BY ABS(julianday(kickoff) - julianday(?)) LIMIT 1",
                    (as_of, row["team_name"], row["team_name"], row["date"]),
                ).fetchone()
                if match is None:
                    continue
                ended = match_end(match["kickoff"])
                cutoff = parse_ts(as_of)
                if cutoff is not None and (ended is None or ended > cutoff):
                    continue
                from backend.app.prediction_engine import _competition_family

                if _competition_family(match["competition"]) != family:
                    continue
                opponent_label = (
                    match["away_team"] if match["home_team"] == row["team_name"] else match["home_team"]
                )
                opponent = _team_core(conn, family, opponent_label)
                if opponent and opponent != own and opponent in table:
                    values.append(table[opponent])
            if values:
                opponent_strength = sum(values) / len(values)

    # Qualité décomposée : l'identité, la source et l'échantillon ne mesurent
    # pas la même chose. Les composantes restent séparées ; le minimum borné
    # n'est qu'un résumé conservateur, jamais une probabilité.
    def optional_count(sql: str) -> int:
        try:
            return int(conn.execute(sql, (player_key,)).fetchone()[0] or 0)
        except sqlite3.OperationalError:
            return 0

    external_sources = optional_count(
        "SELECT COUNT(*) FROM player_external_ids WHERE player_key=?"
    )
    confirmed_membership = optional_count(
        "SELECT COUNT(*) FROM player_team_memberships "
        "WHERE player_key=? AND is_current_confirmed=1"
    )
    identity_confidence = 1.0 if (external_sources and confirmed_membership) else 0.8 if external_sources else 0.5
    source_reliabilities = [
        float(r["row_reliability"]) for r in rows if r.get("row_reliability") is not None
    ]
    data_sources = sorted({str(r.get("source") or "inconnue") for r in rows})
    source_quality = (
        sum(source_reliabilities) / len(source_reliabilities) if source_reliabilities else None
    )
    latest_date = rows[0]["date"] if rows else None
    freshness_days = None
    if latest_date:
        try:
            observed = datetime.fromisoformat(str(latest_date).replace("Z", "+00:00"))
            as_of_dt = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
            if as_of_dt.tzinfo is None:
                as_of_dt = as_of_dt.replace(tzinfo=timezone.utc)
            freshness_days = max(0, (as_of_dt - observed).days)
        except (TypeError, ValueError):
            freshness_days = None
    completeness = (
        sum(1 for v in per90.values() if v is not None) / len(per90) if per90 else 0.0
    )
    quality = {
        "identity_confidence": round(identity_confidence, 3),
        "identity_basis": {
            "external_ids": int(external_sources),
            "confirmed_membership": bool(confirmed_membership),
            "canonical_team_id": player["canonical_team_id"],
        },
        "source_quality": round(source_quality, 4) if source_quality is not None else None,
        "source_quality_basis": "moyenne des fiabilités de source des lignes utilisées ; null si non renseignée",
        "sources": data_sources,
        "sample_reliability": round(reliability, 4),
        "sample_basis": f"n90/(n90+k), k={k}, n90={round(n90, 3)}",
        "freshness_days": freshness_days,
        "completeness": round(completeness, 4),
        "missing_metrics": sorted(name for name, value in per90.items() if value is None),
        "consistency": "non calculée" if not rows else "source et club issus de la même ligne de statistiques",
        "bounded_min": round(min(
            identity_confidence,
            source_quality if source_quality is not None else 0.5,
            reliability,
            completeness,
        ), 4),
    }

    return PlayerProfile(
        player_key=player_key,
        display_name=player["display_name"],
        position_group=group,
        team_id=player["canonical_team_id"],
        as_of=as_of,
        windows=windows,
        season=season,
        per90=per90,
        contribution=contribution,
        reliability=reliability,
        uncertainty=uncertainty,
        regularity=regularity,
        minutes_stability=minutes_stability,
        availability=availability_status(conn, player_key, as_of),
        start_probability=start_probability(conn, player_key, as_of, player["canonical_team_id"]),
        coverage={
            "matches_with_minutes": season.matches,
            "rows_seen": len(rows),
            "metrics_available": sum(1 for v in per90.values() if v is not None),
            "metrics_expected": len(per90),
            "contribution_is_proxy": proxy,
            "temporal_audit": availability_audit,
            "temporal_rule": "available_at <= as_of et kickoff+120min <= as_of",
            "contribution_raw": round(raw_contribution, 4) if raw_contribution is not None else None,
            "prior_available": prior is not None,
        },
        offensive=offensive,
        defensive=defensive,
        # Un percentile n'est publié que si l'échantillon est suffisant :
        # sinon un joueur à deux matchs passerait devant un titulaire.
        rating=(
            _position_percentile(conn, group, raw_contribution, as_of)
            if reliability >= 0.4 else None
        ),
        start_rate=start_rate,
        opponent_strength_mean=opponent_strength,
        recent_minutes_mean=recent_minutes_mean,
        quality=quality,
    )


_POOL_CACHE: dict[tuple[str, str, str], list["PlayerProfile"]] = {}
# Le cache n'est activé que par les traitements par lots (backtest), jamais par
# l'API : une écriture en base doit être visible immédiatement.
POOL_CACHE_ENABLED = False


def enable_pool_cache(enabled: bool = True) -> None:
    if not enabled:
        _POOL_CACHE.clear()
    globals()["POOL_CACHE_ENABLED"] = bool(enabled)


def team_pool(
    conn: sqlite3.Connection, team_id: str, as_of: str
) -> list[PlayerProfile]:
    """Profils des joueurs rattachés à une équipe à la date de référence.

    Quand le cache est activé (backtest uniquement), il est indexé par mois :
    aucune donnée du mois en cours n'est utilisée, ce qui garantit l'absence de
    fuite intra-mois et garde le backtest rapide.
    """
    if not team_id:
        return []
    month = as_of[:7] + "-01"
    key = (str(conn.execute("PRAGMA database_list").fetchone()[2]), team_id, month)
    cached = _POOL_CACHE.get(key) if POOL_CACHE_ENABLED else None
    if cached is not None:
        return cached
    # En analyse live, le profil doit refléter les informations connues à
    # l'instant exact de l'analyse (absences du jour incluses). Le cache de
    # backtest conserve volontairement une coupure au début du mois.
    profile_as_of = month if POOL_CACHE_ENABLED else as_of
    rows = conn.execute(
        "SELECT player_key FROM players WHERE canonical_team_id=?", (team_id,)
    ).fetchall()
    profiles = []
    for row in rows:
        profile = build_profile(conn, row["player_key"], profile_as_of)
        if profile is not None:
            profiles.append(profile)
    if POOL_CACHE_ENABLED:
        _POOL_CACHE[key] = profiles
    return profiles


def persist_profiles(conn: sqlite3.Connection, profiles: Iterable[PlayerProfile]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    for profile in profiles:
        conn.execute(
            "INSERT OR REPLACE INTO player_ratings"
            "(player_key, as_of, team_id, position_group, matches_used, minutes, "
            "attack_rate, defence_rate, overall_rate, reliability, uncertainty, "
            "model_version, computed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                profile.player_key, profile.as_of, profile.team_id, profile.position_group,
                profile.season.matches, profile.season.minutes,
                profile.per90.get("goals"), profile.per90.get("tackles"),
                profile.contribution, profile.reliability, profile.uncertainty,
                MODEL_VERSION, now,
            ),
        )
        written += 1
    conn.commit()
    return written


def intelligence_coverage(conn: sqlite3.Connection) -> dict[str, Any]:
    """Couverture réelle de l'intelligence individuelle (aucune estimation)."""
    total = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    rated = conn.execute("SELECT COUNT(DISTINCT player_key) FROM player_ratings").fetchone()[0]
    with_minutes = conn.execute(
        "SELECT COUNT(DISTINCT player_key) FROM player_match_stats "
        "WHERE stats_json LIKE '%\"minutes\"%'"
    ).fetchone()[0]
    with_xg = conn.execute(
        "SELECT COUNT(DISTINCT player_key) FROM player_match_stats "
        "WHERE stats_json LIKE '%expected_goals%'"
    ).fetchone()[0]
    teams_total = conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
    teams_with_players = conn.execute(
        "SELECT COUNT(DISTINCT canonical_team_id) FROM players "
        "WHERE canonical_team_id IS NOT NULL AND canonical_team_id <> ''"
    ).fetchone()[0]
    per_position = {
        row[0] or "unknown": row[1]
        for row in conn.execute(
            "SELECT position_group, COUNT(*) FROM players GROUP BY position_group"
        )
    }
    return {
        "players_total": total,
        "players_with_minutes": with_minutes,
        "players_with_xg": with_xg,
        "players_rated": rated,
        "rated_ratio": round(rated / total, 4) if total else 0.0,
        "teams_total": teams_total,
        "teams_with_player_pool": teams_with_players,
        "players_per_position": per_position,
    }
