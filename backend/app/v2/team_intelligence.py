"""Intelligence collective (L3b) : forces, forme, niveau des adversaires.

Modèle : Poisson log-linéaire avec avantage du terrain, décroissance
temporelle et pénalité ridge, estimé par montée de gradient.

    log λ_dom = base_dom + attaque_dom - défense_ext
    log λ_ext = base_ext + attaque_ext - défense_dom

La forme récente n'est pas un décor : elle produit `form_delta`, qui est
ensuite injecté dans les λ (voir `form_effect`). Son poids est volontairement
borné et mesurable en backtest.
"""
from __future__ import annotations

import math
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from backend.app.v3.temporal import MATCH_WINDOW, match_end

MODEL_VERSION = "team-v2.0"

# Paramètres de lissage : jamais codés « au hasard », ils sont bornés et
# vérifiables ; leur effet est mesuré en backtest.
HALF_LIFE_DAYS = 365.0
RIDGE = 0.12
ITERATIONS = 160
LEARNING_RATE = 0.06
FORM_CAP = 0.10          # effet maximal de la forme sur log λ
MIN_MATCHES = 5


@dataclass
class Result:
    home_id: str
    away_id: str
    home_goals: int
    away_goals: int
    kickoff: datetime


@dataclass
class TeamStrength:
    team_id: str
    competition_id: str
    as_of: str
    attack: float = 0.0
    defence: float = 0.0
    elo: float = 1500.0
    form_points: float | None = None
    form_delta: float | None = None
    matches_used: int = 0
    opponent_strength_mean: float | None = None
    reliability: float = 0.0
    goals_for_mean: float | None = None
    goals_against_mean: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "team_id": self.team_id,
            "competition_id": self.competition_id,
            "as_of": self.as_of,
            "attack": round(self.attack, 4),
            "defence": round(self.defence, 4),
            "elo": round(self.elo, 1),
            "form_points": round(self.form_points, 3) if self.form_points is not None else None,
            "form_delta": round(self.form_delta, 3) if self.form_delta is not None else None,
            "matches_used": self.matches_used,
            "opponent_strength_mean": (
                round(self.opponent_strength_mean, 4)
                if self.opponent_strength_mean is not None else None
            ),
            "reliability": round(self.reliability, 4),
            "goals_for_mean": (
                round(self.goals_for_mean, 3) if self.goals_for_mean is not None else None
            ),
            "goals_against_mean": (
                round(self.goals_against_mean, 3) if self.goals_against_mean is not None else None
            ),
        }


@dataclass
class LeagueFit:
    attack: dict[str, float] = field(default_factory=dict)
    defence: dict[str, float] = field(default_factory=dict)
    base_home: float = 0.0
    base_away: float = 0.0
    home_advantage: float = 0.0
    matches: int = 0
    games_per_team: dict[str, int] = field(default_factory=dict)


def parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


_TEAM_ID_CACHE: dict[tuple[str, str], str | None] = {}


def _team_core(conn: sqlite3.Connection, family: str, raw: object) -> str | None:
    """Résout un libellé en noyau canonique d'équipe, avec cache mémoire.

    Le noyau (partie après la famille) est stable même quand le même club
    apparaît sous deux libellés de compétition différents.
    """
    from backend.app.v2.team_registry import registry_for

    key = (family, str(raw or ""))
    if key in _TEAM_ID_CACHE:
        return _TEAM_ID_CACHE[key]
    registry = registry_for(conn)
    resolved = registry.resolve(raw, family).team_id
    core = resolved.split(":", 1)[-1] if resolved else None
    _TEAM_ID_CACHE[key] = core
    return core


def _results_from_history(
    conn: sqlite3.Connection, competition_id: str, before: str
) -> list[Result]:
    """Repli sur `historical_matches` (30 352 lignes vérifiées).

    Utilisé quand la table `fixtures` ne couvre pas la compétition : le moteur
    ne doit jamais dépendre d'un backfill partiel.
    """
    from backend.app.prediction_engine import load_relevant_historical_rows

    rows = load_relevant_historical_rows(
        conn, competition_id, before, family=competition_id
    )
    results: list[Result] = []
    cutoff = parse_dt(before)
    for row in rows:
        if row.get("home_score") is None or row.get("away_score") is None:
            continue
        kickoff = parse_dt(row.get("kickoff"))
        prefix = _slug(competition_id)
        home_core = _team_core(conn, competition_id, row.get("home_team"))
        away_core = _team_core(conn, competition_id, row.get("away_team"))
        if kickoff is None or not home_core or not away_core or home_core == away_core:
            continue
        # Un score n'existe qu'après la fin de la rencontre : un match encore
        # en jeu à `before` ne peut pas informer la prédiction.
        ended = match_end(kickoff)
        if cutoff is not None and (ended is None or ended > cutoff):
            continue
        results.append(
            Result(
                home_id=f"{prefix}:{home_core}",
                away_id=f"{prefix}:{away_core}",
                home_goals=int(row["home_score"]),
                away_goals=int(row["away_score"]),
                kickoff=kickoff,
            )
        )
    results.sort(key=lambda item: item.kickoff)
    return results


def load_results(
    conn: sqlite3.Connection, competition_id: str, before: str
) -> list[Result]:
    """Résultats terminés strictement avant la date de référence.

    Source primaire : `fixtures` (si suffisamment couverte). Repli automatic :
    `historical_matches`, pour ne jamais perdre l'historique réel à cause d'un
    backfill incomplet.
    """
    rows = conn.execute(
        "SELECT home_team_id, away_team_id, home_score, away_score, kickoff_utc "
        "FROM fixtures WHERE competition_id=? AND home_score IS NOT NULL AND away_score IS NOT NULL "
        "AND kickoff_utc < ? ORDER BY kickoff_utc",
        (competition_id, before),
    ).fetchall()
    cutoff = parse_dt(before)
    results = []
    for row in rows:
        kickoff = parse_dt(row["kickoff_utc"])
        if kickoff is None:
            continue
        ended = match_end(kickoff)
        if cutoff is not None and (ended is None or ended > cutoff):
            continue
        results.append(
            Result(
                home_id=row["home_team_id"],
                away_id=row["away_team_id"],
                home_goals=int(row["home_score"]),
                away_goals=int(row["away_score"]),
                kickoff=kickoff,
            )
        )
    if len(results) < 20:
        fallback = _results_from_history(conn, competition_id, before)
        if len(fallback) > len(results):
            return fallback
    return results


def _slug(value: object) -> str:
    import re
    import unicodedata

    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "unknown"


def _weight(kickoff: datetime, as_of: datetime) -> float:
    age_days = max(0.0, (as_of - kickoff).total_seconds() / 86400.0)
    return 0.5 ** (age_days / HALF_LIFE_DAYS)


def fit_league(
    results: Sequence[Result], as_of: datetime, *, iterations: int = ITERATIONS
) -> LeagueFit:
    """Estime attaque/défense par montée de gradient (Poisson pondéré)."""
    if not results:
        return LeagueFit()

    teams: set[str] = set()
    weighted_home = weighted_away = 0.0
    weight_total = 0.0
    for match in results:
        teams.add(match.home_id)
        teams.add(match.away_id)
        w = _weight(match.kickoff, as_of)
        weighted_home += match.home_goals * w
        weighted_away += match.away_goals * w
        weight_total += w

    attack = {team: 0.0 for team in teams}
    defence = {team: 0.0 for team in teams}
    games: dict[str, int] = {team: 0 for team in teams}
    for match in results:
        games[match.home_id] += 1
        games[match.away_id] += 1
    weight_per_team: dict[str, float] = {team: 0.0 for team in teams}
    for match in results:
        w = _weight(match.kickoff, as_of)
        weight_per_team[match.home_id] += w
        weight_per_team[match.away_id] += w

    home_rate = max(weighted_home / weight_total, 0.05) if weight_total else 1.4
    away_rate = max(weighted_away / weight_total, 0.05) if weight_total else 1.1

    for _ in range(iterations):
        grad_attack = {team: 0.0 for team in teams}
        grad_defence = {team: 0.0 for team in teams}
        for match in results:
            w = _weight(match.kickoff, as_of)
            lam_h = math.exp(attack[match.home_id] - defence[match.away_id])
            lam_a = math.exp(attack[match.away_id] - defence[match.home_id])
            # Dérivées de la log-vraisemblance Poisson.
            gh = w * (match.home_goals - home_rate * lam_h)
            ga = w * (match.away_goals - away_rate * lam_a)
            grad_attack[match.home_id] += gh
            grad_defence[match.away_id] -= gh
            grad_attack[match.away_id] += ga
            grad_defence[match.home_id] -= ga
        for team in teams:
            denom = weight_per_team.get(team, 0.0) + RIDGE * 10
            if denom <= 0:
                continue
            attack[team] += LEARNING_RATE * (grad_attack[team] / denom) - RIDGE * attack[team] * 0.01
            defence[team] += LEARNING_RATE * (grad_defence[team] / denom) - RIDGE * defence[team] * 0.01
        # Contrainte d'identifiabilité : moyenne nulle.
        mean_attack = sum(attack.values()) / len(attack)
        mean_defence = sum(defence.values()) / len(defence)
        for team in teams:
            attack[team] -= mean_attack
            defence[team] -= mean_defence

    return LeagueFit(
        attack=attack,
        defence=defence,
        base_home=math.log(home_rate),
        base_away=math.log(away_rate),
        home_advantage=0.0,
        matches=len(results),
        games_per_team=games,
    )


def fit_elo(results: Sequence[Result], *, k: float = 20.0, home_adv: float = 60.0) -> dict[str, float]:
    """Elo simple, sans fuite : les matchs sont traités dans l'ordre chronologique."""
    ratings: dict[str, float] = {}

    def rating(team: str) -> float:
        return ratings.setdefault(team, 1500.0)

    for match in results:
        home = rating(match.home_id)
        away = rating(match.away_id)
        expected_home = 1.0 / (1.0 + 10 ** ((away - home - home_adv) / 400.0))
        if match.home_goals > match.away_goals:
            actual = 1.0
        elif match.home_goals == match.away_goals:
            actual = 0.5
        else:
            actual = 0.0
        # Facteur de marge de buts (standard Elo football).
        margin = abs(match.home_goals - match.away_goals)
        multiplier = 1.0 if margin <= 1 else (1.5 if margin == 2 else (1.75 + (margin - 3) / 8))
        delta = k * multiplier * (actual - expected_home)
        ratings[match.home_id] = home + delta
        ratings[match.away_id] = away - delta
    return ratings


def form_stats(
    results: Sequence[Result], team_id: str, as_of: datetime, window: int = 10
) -> dict[str, Any]:
    games = [
        match for match in results
        if match.home_id == team_id or match.away_id == team_id
    ]
    games.sort(key=lambda m: m.kickoff, reverse=True)
    recent = games[:window]
    if not recent:
        return {"matches": 0, "points_per_match": None, "form_delta": None,
                "goals_for": None, "goals_against": None}

    def points(match: Result) -> int:
        scored = match.home_goals if match.home_id == team_id else match.away_goals
        conceded = match.away_goals if match.home_id == team_id else match.home_goals
        return 3 if scored > conceded else (1 if scored == conceded else 0)

    points_list = [points(m) for m in recent]
    last_five = points_list[:5]
    previous = points_list[5:10]
    delta = None
    if previous:
        delta = sum(last_five) / len(last_five) - sum(previous) / len(previous)
    goals_for = sum(
        m.home_goals if m.home_id == team_id else m.away_goals for m in recent
    ) / len(recent)
    goals_against = sum(
        m.away_goals if m.home_id == team_id else m.home_goals for m in recent
    ) / len(recent)
    return {
        "matches": len(recent),
        "points_per_match": sum(points_list) / len(points_list),
        "form_delta": delta,
        "goals_for": goals_for,
        "goals_against": goals_against,
    }


def form_effect(form_delta: float | None, weight: float = 1.0) -> float:
    """Effet de la forme sur log λ, borné.

    Une équipe qui prend 2,0 points/match sur ses 5 derniers alors qu'elle en
    prenait 1,0 sur les 5 précédents gagne +0,10 en log λ, plafonné à ±0,10.
    """
    if form_delta is None:
        return 0.0
    effect = 0.05 * form_delta * weight
    return max(-FORM_CAP, min(FORM_CAP, effect))


ESTIMATE_CACHE_VERSION = "team-strength-v1"
_ESTIMATE_CACHE: dict[tuple[Any, ...], dict[str, TeamStrength]] = {}
_ESTIMATE_LOCK = threading.Lock()
# Le fitting est une propriété de la compétition et du cutoff, pas des deux
# équipes demandées. Sans ce cache séparé, chaque rencontre d'une même
# compétition refaisait la même régression (~0,4 s) parce que `team_ids`
# figurait dans la clé du cache précédent.
_LEAGUE_CACHE: dict[tuple[Any, ...], tuple[list[Result], LeagueFit, dict[str, float]]] = {}
_LEAGUE_CACHE_MAX = 32


def _data_version(conn: sqlite3.Connection) -> str:
    """Empreinte des données d'entrée, insensible aux écritures de journal."""
    from backend.app.v2.team_registry import input_fingerprint

    return input_fingerprint(conn)


def _history_fingerprint(conn: sqlite3.Connection) -> tuple[Any, ...]:
    """Empreinte des seuls résultats historiques utilisés par le fitting.

    `PRAGMA data_version` change aussi quand le contexte d'analyse est écrit ;
    l'utiliser ici invalidait le cache de compétition à chaque rencontre, alors
    que les résultats historiques n'avaient pas bougé.
    """
    try:
        row = conn.execute(
            "SELECT COUNT(*), MAX(kickoff), MAX(updated_at) FROM historical_matches"
        ).fetchone()
    except sqlite3.Error:
        return ("unavailable",)
    return tuple(row) if row is not None else ("empty",)


def estimate(
    conn: sqlite3.Connection,
    competition_id: str,
    team_ids: Iterable[str],
    as_of: str,
) -> dict[str, TeamStrength]:
    """Forces complètes des équipes demandées, à la date de référence.

    Le résultat est mémorisé pour une version de données et un cutoff donnés.
    Toute écriture commitée dans la base change `PRAGMA data_version` et
    invalide donc le calcul ; aucune donnée postérieure au cutoff n'entre dans
    la clé ni dans le résultat.
    """
    reference = parse_dt(as_of)
    if reference is None:
        return {}
    team_ids = tuple(team_ids)
    key = (
        ESTIMATE_CACHE_VERSION,
        _data_version(conn),
        str(conn.execute("PRAGMA database_list").fetchone()[2]),
        competition_id,
        as_of,
        team_ids,
    )
    with _ESTIMATE_LOCK:
        cached = _ESTIMATE_CACHE.get(key)
        if cached is not None:
            return dict(cached)

    league_key = (
        ESTIMATE_CACHE_VERSION,
        _history_fingerprint(conn),
        competition_id,
        as_of,
    )
    with _ESTIMATE_LOCK:
        league = _LEAGUE_CACHE.get(league_key)
    if league is None:
        loaded = load_results(conn, competition_id, as_of)
        league = (loaded, fit_league(loaded, reference), fit_elo(loaded))
        with _ESTIMATE_LOCK:
            if len(_LEAGUE_CACHE) >= _LEAGUE_CACHE_MAX:
                _LEAGUE_CACHE.clear()
            _LEAGUE_CACHE[league_key] = league
    results, fit, elo = league
    strengths: dict[str, TeamStrength] = {}
    for team_id in team_ids:
        team_games = [m for m in results if m.home_id == team_id or m.away_id == team_id]
        form = form_stats(results, team_id, reference)
        opponents = []
        for match in team_games[-10:]:
            opponent = match.away_id if match.home_id == team_id else match.home_id
            opponents.append(elo.get(opponent, 1500.0))
        strengths[team_id] = TeamStrength(
            team_id=team_id,
            competition_id=competition_id,
            as_of=as_of,
            attack=fit.attack.get(team_id, 0.0),
            defence=fit.defence.get(team_id, 0.0),
            elo=elo.get(team_id, 1500.0),
            form_points=form["points_per_match"],
            form_delta=form["form_delta"],
            matches_used=len(team_games),
            opponent_strength_mean=(sum(opponents) / len(opponents)) if opponents else None,
            reliability=len(team_games) / (len(team_games) + 10.0),
            goals_for_mean=form["goals_for"],
            goals_against_mean=form["goals_against"],
        )
    strengths["__league__"] = TeamStrength(  # type: ignore[assignment]
        team_id="__league__",
        competition_id=competition_id,
        as_of=as_of,
        attack=fit.base_home,
        defence=fit.base_away,
        matches_used=fit.matches,
        reliability=1.0,
    )
    with _ESTIMATE_LOCK:
        if len(_ESTIMATE_CACHE) >= 128:
            _ESTIMATE_CACHE.clear()
        _ESTIMATE_CACHE[key] = strengths
    return strengths


def persist_strengths(
    conn: sqlite3.Connection, strengths: dict[str, TeamStrength]
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    for team_id, item in strengths.items():
        if team_id == "__league__":
            continue
        conn.execute(
            "INSERT OR REPLACE INTO team_strength_asof"
            "(team_id, competition_id, as_of, venue, attack, defence, elo, form_points, "
            "form_delta, matches_used, opponent_strength_mean, reliability, model_version, computed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                item.team_id, item.competition_id, item.as_of, "all", item.attack,
                item.defence, item.elo, item.form_points, item.form_delta,
                item.matches_used, item.opponent_strength_mean, item.reliability,
                MODEL_VERSION, now,
            ),
        )
        written += 1
    conn.commit()
    return written


def league_baselines(conn: sqlite3.Connection, competition_id: str, before: str) -> dict[str, float]:
    """Moyennes de buts domicile/extérieur et avantage terrain mesurés."""
    cutoff = parse_dt(before)
    limit = (cutoff - MATCH_WINDOW).isoformat() if cutoff is not None else before
    row = conn.execute(
        "SELECT COUNT(*), AVG(home_score), AVG(away_score) FROM fixtures "
        "WHERE competition_id=? AND home_score IS NOT NULL AND away_score IS NOT NULL "
        "AND kickoff_utc < ?",
        (competition_id, limit),
    ).fetchone()
    count, home_mean, away_mean = (row[0] or 0), (row[1] or 1.4), (row[2] or 1.1)
    return {
        "matches": count,
        "home_mean": float(home_mean),
        "away_mean": float(away_mean),
        "home_advantage": math.log(max(home_mean, 0.1)) - math.log(max(away_mean, 0.1)),
    }
