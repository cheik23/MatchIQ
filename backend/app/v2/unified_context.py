"""Fusion joueurs <-> équipes (L4) : contexte analytique unifié par match.

C'est le seul module autorisé à lire à la fois l'intelligence individuelle et
l'intelligence collective.

Principe anti-double-comptage (voir docs/matchiq-v2/unified-intelligence-engine.md) :

    niveau  = forces collectives estimées sur les résultats (buts déjà inclus)
    écart   = qualité de l'XI probable - qualité de l'XI de référence

`XI de référence` = les onze joueurs les plus utilisés de la saison (la
composition « habituelle »). `XI probable` = les onze joueurs dont les minutes
attendues au prochain match sont les plus élevées (titularisations récentes ×
disponibilité). Quand les deux XI sont identiques, l'écart est **exactement**
nul : le modèle se réduit au modèle collectif.

Trois modes explicites :
- `individual_collective` : forces collectives ET effectifs individuels suffisants ;
- `collective_only` : forces collectives utilisables, données joueurs insuffisantes ;
- `insufficient_data` : trop peu de résultats pour produire une évaluation fiable.

Aucune pénalité arbitraire : l'effet d'une absence est la différence de
contribution mesurée entre le titulaire et son remplaçant, pondérée par la
fiabilité de l'échantillon. Si le remplaçant n'a aucune donnée, l'écart est
calculé sur la qualité connue (le slot vaut 0) et signalé comme tel.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.app.v2 import team_intelligence as ti
from backend.app.v2.goals_model import estimate_rho, market_probabilities, expected_goals
from backend.app.v2.player_intelligence import PlayerProfile, team_pool
from backend.app.v2.team_registry import TeamRegistry, registry_for

MODEL_VERSION = "fusion-v2.1"
DELTA_CAP = 0.35
MIN_HISTORY = 20
MIN_PLAYERS = 11
REFERENCE_XI = 11
BENCH_SIZE = 5
RELIABILITY_FLOOR = 0.20
RHO_CACHE: dict[str, float] = {}

MODE_INDIVIDUAL = "individual_collective"
MODE_COLLECTIVE = "collective_only"
MODE_INSUFFICIENT = "insufficient_data"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _availability_factor(status: str) -> float:
    return {
        "out": 0.0,
        "suspended": 0.0,
        "doubtful": 0.5,
        "available": 1.0,
        "unknown": 1.0,
    }.get(status, 1.0)


def _clip(value: float, bound: float = DELTA_CAP) -> float:
    return max(-bound, min(bound, value))


@dataclass
class XISelection:
    """Comparaison XI probable / XI de référence pour une équipe."""

    probable: list[dict[str, Any]] = field(default_factory=list)
    reference: list[dict[str, Any]] = field(default_factory=list)
    changes: list[dict[str, Any]] = field(default_factory=list)
    current: float = 0.0
    reference_total: float = 0.0
    delta_ratio: float = 0.0
    reliability: float = 0.0
    covered_slots: int = 0
    evaluated_count: int = 0
    bench_strength: float | None = None
    identical: bool = False
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "xi_probable": self.probable,
            "xi_reference": self.reference,
            "changes": self.changes,
            "capacity_current": round(self.current, 4),
            "capacity_reference": round(self.reference_total, 4),
            "delta_ratio": round(self.delta_ratio, 6),
            "reliability": round(self.reliability, 4),
            "covered_slots": self.covered_slots,
            "evaluated_players": self.evaluated_count,
            "bench_strength": round(self.bench_strength, 4) if self.bench_strength is not None else None,
            "identical_xi": self.identical,
            "notes": self.notes,
        }


def select_xi(profiles: list[PlayerProfile]) -> XISelection:
    """Compare l'XI probable à l'XI de référence, sans aucune donnée inventée."""
    evaluated = [p for p in profiles if p.contribution is not None]
    if not evaluated:
        return XISelection(notes=["Aucun joueur avec une contribution mesurable."])

    reference_pool = sorted(
        evaluated, key=lambda p: (p.season.minutes, p.player_key), reverse=True
    )[:REFERENCE_XI]
    available = [
        p for p in evaluated if _availability_factor(p.availability) > 0.0
    ]
    if not available:
        available = evaluated
    probable_pool = sorted(
        available, key=lambda p: (p.expected_minutes, p.player_key), reverse=True
    )[:REFERENCE_XI]

    reference_keys = {p.player_key for p in reference_pool}
    probable_keys = {p.player_key for p in probable_pool}
    identical = reference_keys == probable_keys

    reference_total = math.fsum(p.contribution or 0.0 for p in reference_pool)
    if identical:
        # Composition habituelle : l'apport individuel est nul par construction.
        current = reference_total
    else:
        current = math.fsum(
            (p.contribution or 0.0) * _availability_factor(p.availability)
            for p in probable_pool
        )

    delta_ratio = (current - reference_total) / reference_total if reference_total > 0 else 0.0
    reliability = (
        sum(p.reliability for p in probable_pool) / len(probable_pool) if probable_pool else 0.0
    )

    changes = []
    reference_by_key = {p.player_key: p for p in reference_pool}
    probable_by_key = {p.player_key: p for p in probable_pool}
    for key, player in reference_by_key.items():
        if key not in probable_by_key:
            changes.append(
                {
                    "player_key": key,
                    "name": player.display_name,
                    "direction": "out",
                    "reason": f"disponibility={player.availability}",
                    "contribution": round(player.contribution or 0.0, 4),
                }
            )
    for key, player in probable_by_key.items():
        if key not in reference_by_key:
            changes.append(
                {
                    "player_key": key,
                    "name": player.display_name,
                    "direction": "in",
                    "reason": f"expected_minutes={round(player.expected_minutes, 1)}",
                    "contribution": round(player.contribution or 0.0, 4),
                }
            )

    bench = sorted(
        [p for p in evaluated if p.player_key not in probable_keys],
        key=lambda p: (p.expected_minutes, p.player_key),
        reverse=True,
    )[:BENCH_SIZE]
    bench_strength = (
        math.fsum(p.contribution or 0.0 for p in bench) / len(bench) if bench else None
    )

    notes = []
    if len(probable_pool) < REFERENCE_XI:
        notes.append(
            f"XI probable incomplet : {len(probable_pool)} joueurs évaluables sur {REFERENCE_XI}."
        )
    if not identical and any(
        _availability_factor(p.availability) < 1.0 for p in probable_pool
    ):
        notes.append("Au moins un joueur probable est incertain ou indisponible.")

    def _brief(player: PlayerProfile) -> dict[str, Any]:
        return {
            "player_key": player.player_key,
            "name": player.display_name,
            "position": player.position_group,
            "contribution": round(player.contribution or 0.0, 4),
            "minutes": player.season.minutes,
            "matches": player.season.matches,
            "expected_minutes": round(player.expected_minutes, 1),
            "start_probability": (
                round(player.start_probability, 3)
                if player.start_probability is not None else None
            ),
            "availability": player.availability,
            "reliability": round(player.reliability, 3),
        }

    return XISelection(
        probable=[_brief(p) for p in probable_pool],
        reference=[_brief(p) for p in reference_pool],
        changes=changes,
        current=current,
        reference_total=reference_total,
        delta_ratio=delta_ratio,
        reliability=reliability,
        covered_slots=len(probable_pool),
        evaluated_count=len(evaluated),
        bench_strength=bench_strength,
        identical=identical,
        notes=notes,
    )


def _capacity(profiles: list[PlayerProfile]) -> tuple[float, float, int, float]:
    """Compatibilité : (capacité probable, capacité de référence, joueurs, fiabilité)."""
    selection = select_xi(profiles)
    return (
        selection.current,
        selection.reference_total,
        len(selection.probable),
        selection.reliability,
    )


@dataclass
class MatchContext:
    match: dict[str, Any]
    as_of: str
    mode: str
    competition_id: str
    home_team_id: str | None
    away_team_id: str | None
    home: ti.TeamStrength | None
    away: ti.TeamStrength | None
    base_home: float
    base_away: float
    delta_attack_home: float
    delta_attack_away: float
    delta_defence_home: float
    delta_defence_away: float
    rho: float
    coverage: dict[str, Any]
    players: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    abstain_reason: str | None = None
    inputs_hash: str = ""
    context_version: int = 0
    xi: dict[str, Any] = field(default_factory=dict)
    availability: dict[str, Any] = field(default_factory=dict)
    fusion_active: bool = False
    fusion_reason: str = ""

    # ------------------------------------------------------------------
    def lambdas(self) -> tuple[float, float]:
        if self.home is None or self.away is None:
            raise ValueError("Contexte incomplet : forces d'équipe absentes.")
        return expected_goals(
            base_home=self.base_home,
            base_away=self.base_away,
            attack_home=self.home.attack,
            attack_away=self.away.attack,
            defence_home=self.home.defence,
            defence_away=self.away.defence,
            form_home=ti.form_effect(self.home.form_delta),
            form_away=ti.form_effect(self.away.form_delta),
            delta_attack_home=self.delta_attack_home,
            delta_attack_away=self.delta_attack_away,
            delta_defence_home=self.delta_defence_home,
            delta_defence_away=self.delta_defence_away,
        )

    def probabilities(self) -> dict[str, Any]:
        home_lambda, away_lambda = self.lambdas()
        probs, labels, grid = market_probabilities(home_lambda, away_lambda, self.rho)
        return {
            "home_lambda": home_lambda,
            "away_lambda": away_lambda,
            "probabilities": probs,
            "labels": labels,
            "grid": grid,
        }

    def as_dict(self) -> dict[str, Any]:
        home_lambda, away_lambda = (None, None)
        if self.home is not None and self.away is not None:
            home_lambda, away_lambda = self.lambdas()
        return {
            "match": self.match,
            "as_of": self.as_of,
            "mode": self.mode,
            "competition_id": self.competition_id,
            "home_team_id": self.home_team_id,
            "away_team_id": self.away_team_id,
            "home_strength": self.home.as_dict() if self.home else None,
            "away_strength": self.away.as_dict() if self.away else None,
            "baseline": {"home": self.base_home, "away": self.base_away},
            "fusion": {
                "mode": self.mode,
                "active": self.fusion_active,
                "reason": self.fusion_reason,
                "delta_attack_home": round(self.delta_attack_home, 4),
                "delta_attack_away": round(self.delta_attack_away, 4),
                "delta_defence_home": round(self.delta_defence_home, 4),
                "delta_defence_away": round(self.delta_defence_away, 4),
                "defence_fusion": (
                    "unavailable"
                    if not self.delta_defence_home and not self.delta_defence_away
                    else "active"
                ),
                "synergy": "not_measured",
                "xi": self.xi,
            },
            "rho": self.rho,
            "expected_goals": {
                "home": round(home_lambda, 4) if home_lambda is not None else None,
                "away": round(away_lambda, 4) if away_lambda is not None else None,
            },
            "coverage": self.coverage,
            "players": self.players,
            "availability": self.availability,
            "notes": self.notes,
            "abstain_reason": self.abstain_reason,
            "inputs_hash": self.inputs_hash,
            "context_version": self.context_version,
            "model_version": MODEL_VERSION,
        }


def _rho_for(conn: sqlite3.Connection, competition_id: str, as_of: str, results) -> float:
    # Clé à l'instant exact : un cache journalier réutiliserait un rho estimé
    # après une rencontre pour une décision antérieure du même jour.
    key = f"{competition_id}|{as_of}"
    if key in RHO_CACHE:
        return RHO_CACHE[key]
    reference = ti.parse_dt(as_of)
    if reference is None or len(results) < 200:
        RHO_CACHE[key] = 0.0
        return 0.0
    fit = ti.fit_league(results, reference, iterations=60)
    lambdas = []
    for match in results:
        lh = math.exp(fit.base_home + fit.attack.get(match.home_id, 0.0)
                      - fit.defence.get(match.away_id, 0.0))
        la = math.exp(fit.base_away + fit.attack.get(match.away_id, 0.0)
                      - fit.defence.get(match.home_id, 0.0))
        lambdas.append((lh, la))
    rho = estimate_rho(results, lambdas)
    RHO_CACHE[key] = rho
    return rho


def _confirmed_lineup(
    conn: sqlite3.Connection, match: dict[str, Any], team_id: str | None, as_of: str
) -> dict[str, bool]:
    """Composition confirmée avant `as_of`, si elle existe réellement."""
    if not team_id or not _has_table(conn, "lineups"):
        return {}
    rows = conn.execute(
        "SELECT player_key, is_starter FROM lineups WHERE fixture_id=? AND team_id=? "
        "AND status='confirmed' AND observed_at < ?",
        (str(match.get("id") or ""), team_id, as_of),
    ).fetchall()
    return {str(row["player_key"]): bool(row["is_starter"]) for row in rows}


def _apply_lineup(profiles: list[PlayerProfile], lineup: dict[str, bool]) -> list[PlayerProfile]:
    """Applique une composition confirmée aux probabilités de titularisation."""
    if not lineup:
        return profiles
    updated = []
    for profile in profiles:
        if profile.player_key in lineup:
            profile.start_probability = 1.0 if lineup[profile.player_key] else 0.0
        elif lineup:
            # Composition confirmée connue : un joueur absent de la feuille ne
            # démarre pas, mais reste disponible sur le banc.
            profile.start_probability = 0.0
        updated.append(profile)
    return updated


def _availability_snapshot(
    conn: sqlite3.Connection, home_team_id: str | None, away_team_id: str | None, as_of: str
) -> dict[str, Any]:
    """Absences valides à `as_of`, sans information postérieure à l'analyse."""
    if not _has_table(conn, "availability_events"):
        return {"as_of": as_of, "events": [], "home": 0, "away": 0,
                "confirmed": 0, "uncertain": 0, "source": "availability_events"}
    team_ids = [team for team in (home_team_id, away_team_id) if team]
    if not team_ids:
        return {"as_of": as_of, "events": [], "home": 0, "away": 0,
                "confirmed": 0, "uncertain": 0, "source": "availability_events"}
    rows = conn.execute(
        "SELECT a.event_id, a.player_key, a.team_id, a.event_type, a.status, "
        "a.expected_return, a.start_date, a.end_date, a.source, a.reliability, a.observed_at, "
        "p.display_name, p.canonical_team_id AS player_team_id FROM availability_events a "
        "LEFT JOIN players p ON p.player_key=a.player_key "
        "WHERE a.observed_at <= ? AND a.start_date <= ? "
        "AND (a.end_date IS NULL OR a.end_date >= ?) "
        "ORDER BY a.player_key, a.observed_at DESC, a.event_id DESC",
        (as_of, as_of[:10], as_of[:10]),
    ).fetchall()
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        raw_team = str(item.get("team_id") or "")
        player_team = item.pop("player_team_id", None)
        resolved = player_team if player_team in team_ids else (raw_team if raw_team in team_ids else None)
        if resolved is None and _has_table(conn, "team_aliases"):
            # Les fournisseurs peuvent écrire `team:udinese` alors que
            # l'identité canonique est `italy-serie-a:udinese`.
            key = raw_team.split(":", 1)[-1].replace("-", " ").strip().casefold()
            aliases = [
                str(candidate[0]) for candidate in conn.execute(
                    "SELECT DISTINCT team_id FROM team_aliases WHERE alias_key=?", (key,)
                ) if str(candidate[0]) in team_ids
            ]
            if len(aliases) == 1:
                resolved = aliases[0]
        if resolved is None:
            continue
        item["resolved_team_id"] = resolved
        latest.setdefault(str(item["player_key"]), item)
    events = list(latest.values())
    for item in events:
        item["side"] = "home" if item["resolved_team_id"] == home_team_id else "away"
        item["confidence"] = "confirmed" if item["status"] in {"out", "suspended"} else "uncertain"
    return {
        "as_of": as_of,
        "cutoff": "observed_at <= as_of",
        "events": events,
        "home": sum(1 for item in events if item["side"] == "home"),
        "away": sum(1 for item in events if item["side"] == "away"),
        "confirmed": sum(1 for item in events if item["confidence"] == "confirmed"),
        "uncertain": sum(1 for item in events if item["confidence"] == "uncertain"),
        "source": "availability_events",
    }


def build_context(
    conn: sqlite3.Connection,
    match: dict[str, Any],
    as_of: str | None = None,
    *,
    registry: TeamRegistry | None = None,
    persist: bool = True,
    strength_provider=None,
    rho_override: float | None = None,
    rho_provider=None,
    ignore_availability: bool = False,
) -> MatchContext:
    """Construit le contexte unifié. Aucune donnée postérieure à `as_of`."""
    from backend.app.prediction_engine import _competition_family

    kickoff = str(match.get("kickoff") or "")
    as_of = as_of or kickoff
    if not as_of:
        raise ValueError("Date de référence absente : impossible de construire un contexte.")
    competition_id = _competition_family(match.get("competition"))
    registry = registry or registry_for(conn)
    home_res, away_res, identity_ok = registry.resolve_pair(
        match.get("home_team"), match.get("away_team"), competition_id
    )

    coverage: dict[str, Any] = {
        "results": 0,
        "players_home": 0,
        "players_away": 0,
        "players_with_contribution": 0,
        "lineups": 0,
        "availability": 0,
        "odds": 0,
        "identity": bool(identity_ok),
    }
    notes: list[str] = []
    if not identity_ok:
        ctx = MatchContext(
            match=match, as_of=as_of, mode=MODE_INSUFFICIENT, competition_id=competition_id,
            home_team_id=home_res.team_id, away_team_id=away_res.team_id,
            home=None, away=None, base_home=0.0, base_away=0.0,
            delta_attack_home=0.0, delta_attack_away=0.0,
            delta_defence_home=0.0, delta_defence_away=0.0, rho=0.0,
            coverage=coverage, notes=[
                f"Identité non résolue : domicile={home_res.method}, extérieur={away_res.method}."
            ],
            abstain_reason="identity_unresolved",
            fusion_reason="identity_unresolved",
        )
        _finalize(conn, ctx, persist)
        return ctx

    if strength_provider is not None:
        strengths = strength_provider(competition_id, [home_res.team_id, away_res.team_id], as_of)
    else:
        strengths = ti.estimate(conn, competition_id, [home_res.team_id, away_res.team_id], as_of)
    home = strengths.get(home_res.team_id)
    away = strengths.get(away_res.team_id)
    league = strengths.get("__league__")
    results = ti.load_results(conn, competition_id, as_of)

    base_home = league.attack if league else 0.35
    base_away = league.defence if league else 0.15
    coverage["results"] = min(home.matches_used if home else 0, away.matches_used if away else 0)

    availability = _availability_snapshot(conn, home_res.team_id, away_res.team_id, as_of)
    availability["match_date"] = str(match.get("kickoff") or "")[:10]
    if ignore_availability:
        availability = {**availability, "events": [], "home": 0, "away": 0,
                        "confirmed": 0, "uncertain": 0, "ignored_for_audit": True}

    lineup_home = _confirmed_lineup(conn, match, home_res.team_id, as_of)
    lineup_away = _confirmed_lineup(conn, match, away_res.team_id, as_of)
    coverage["lineups"] = len(lineup_home) + len(lineup_away)
    coverage["availability"] = len(availability["events"])
    coverage["availability_home"] = availability["home"]
    coverage["availability_away"] = availability["away"]

    home_pool = _apply_lineup(team_pool(conn, home_res.team_id, as_of), lineup_home)
    away_pool = _apply_lineup(team_pool(conn, away_res.team_id, as_of), lineup_away)
    if ignore_availability:
        for profile in home_pool + away_pool:
            profile.availability = "available"

    home_xi = select_xi(home_pool)
    away_xi = select_xi(away_pool)
    coverage["players_home"] = home_xi.evaluated_count
    coverage["players_away"] = away_xi.evaluated_count
    coverage["slots_home"] = home_xi.covered_slots
    coverage["slots_away"] = away_xi.covered_slots
    coverage["players_with_contribution"] = sum(
        1 for p in home_pool + away_pool if p.contribution is not None
    )

    delta_attack_home = 0.0
    delta_attack_away = 0.0
    fusion_reason = ""

    collective_ok = home is not None and away is not None and coverage["results"] >= MIN_HISTORY
    individual_ok = (
        home_xi.evaluated_count >= MIN_PLAYERS
        and away_xi.evaluated_count >= MIN_PLAYERS
        and home_xi.reliability >= RELIABILITY_FLOOR
        and away_xi.reliability >= RELIABILITY_FLOOR
    )

    if not collective_ok:
        mode = MODE_INSUFFICIENT
        notes.append(
            f"Moins de {MIN_HISTORY} résultats compatibles avant le coup d'envoi : "
            "aucune évaluation fiable n'est produite."
        )
        fusion_reason = "insufficient_history"
    elif not individual_ok:
        mode = MODE_COLLECTIVE
        notes.append(
            "Données individuelles insuffisantes : le modèle utilise uniquement les forces "
            "collectives. Aucune statistique joueur n'est inventée."
        )
        fusion_reason = "individual_data_insufficient"
        if home_xi.evaluated_count < MIN_PLAYERS:
            notes.append(
                f"Effectif domicile incomplet ({home_xi.evaluated_count} joueurs évaluables "
                f"sur {MIN_PLAYERS})."
            )
        if away_xi.evaluated_count < MIN_PLAYERS:
            notes.append(
                f"Effectif extérieur incomplet ({away_xi.evaluated_count} joueurs évaluables "
                f"sur {MIN_PLAYERS})."
            )
    else:
        mode = MODE_INDIVIDUAL
        delta_attack_home = _clip(home_xi.delta_ratio * home_xi.reliability)
        delta_attack_away = _clip(away_xi.delta_ratio * away_xi.reliability)
        if home_xi.identical and away_xi.identical:
            fusion_reason = "xi_identical_to_reference"
            delta_attack_home = 0.0
            delta_attack_away = 0.0
            notes.append(
                "XI probable identique au XI de référence pour les deux équipes : "
                "l'apport individuel est nul, le modèle est collectif."
            )
        else:
            fusion_reason = "xi_differs_from_reference"
            for side, xi in (("domicile", home_xi), ("extérieur", away_xi)):
                if xi.changes:
                    notes.append(
                        f"{side.capitalize()} : {len(xi.changes)} changement(s) par rapport "
                        f"au XI de référence (Δ brut {round(xi.delta_ratio, 4)}, "
                        f"fiabilité {round(xi.reliability, 3)})."
                    )

    fusion_active = bool(
        mode == MODE_INDIVIDUAL
        and (abs(delta_attack_home) + abs(delta_attack_away)) > 1e-9
    )

    ctx = MatchContext(
        match=match,
        as_of=as_of,
        mode=mode,
        competition_id=competition_id,
        home_team_id=home_res.team_id,
        away_team_id=away_res.team_id,
        home=home,
        away=away,
        base_home=base_home,
        base_away=base_away,
        delta_attack_home=delta_attack_home,
        delta_attack_away=delta_attack_away,
        # La contribution défensive en buts exige un coefficient κ estimable ;
        # avec les données actuelles il ne l'est pas : on ne l'invente pas.
        delta_defence_home=0.0,
        delta_defence_away=0.0,
        rho=(
            rho_override if rho_override is not None
            else rho_provider(competition_id, as_of) if rho_provider is not None
            else _rho_for(conn, competition_id, as_of, results)
        ),
        coverage=coverage,
        players={
            "home": [p.as_dict() for p in home_pool],
            "away": [p.as_dict() for p in away_pool],
        },
        notes=notes,
        abstain_reason="insufficient_history" if mode == MODE_INSUFFICIENT else None,
        xi={"home": home_xi.as_dict(), "away": away_xi.as_dict()},
        availability=availability,
        fusion_active=fusion_active,
        fusion_reason=fusion_reason,
    )
    _finalize(conn, ctx, persist)
    return ctx


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _semantic_payload(value):
    """Retire les horodatages de rafraîchissement qui ne changent pas le fond."""
    if isinstance(value, dict):
        return {
            key: _semantic_payload(item)
            for key, item in value.items()
            if key not in {"as_of", "created_at", "updated_at"}
        }
    if isinstance(value, list):
        return [_semantic_payload(item) for item in value]
    return value


def _finalize(conn: sqlite3.Connection, ctx: MatchContext, persist: bool) -> None:
    payload = ctx.as_dict()
    canonical = json.dumps(
        _semantic_payload({
            "match": payload["match"],
            "strengths": [payload["home_strength"], payload["away_strength"]],
            "fusion": payload["fusion"],
            "availability": payload["availability"],
            "rho": payload["rho"],
            "mode": payload["mode"],
        }),
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    ctx.inputs_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    payload["inputs_hash"] = ctx.inputs_hash
    if not persist:
        return
    from backend.app.v2.journal import fixture_key

    if not _has_table(conn, "match_analysis_context_versions"):
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS match_analysis_context_versions ("
            "version_id INTEGER PRIMARY KEY AUTOINCREMENT, fixture_key TEXT NOT NULL, "
            "match_id TEXT, competition TEXT, as_of TEXT NOT NULL, inputs_hash TEXT NOT NULL, "
            "payload TEXT NOT NULL, coverage_json TEXT NOT NULL, model_version TEXT NOT NULL, "
            "created_at TEXT NOT NULL, UNIQUE(fixture_key, inputs_hash));"
            "CREATE INDEX IF NOT EXISTS idx_context_versions_fixture "
            "ON match_analysis_context_versions(fixture_key, created_at DESC);"
        )

    key = fixture_key(ctx.match)
    created = _now()
    row = conn.execute(
        "SELECT version_id FROM match_analysis_context_versions "
        "WHERE fixture_key=? AND inputs_hash=?", (key, ctx.inputs_hash),
    ).fetchone()
    if row is None:
        cursor = conn.execute(
            "INSERT INTO match_analysis_context_versions"
            "(fixture_key, match_id, competition, as_of, inputs_hash, payload, coverage_json, "
            "model_version, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (key, str(ctx.match.get("id") or ""), ctx.match.get("competition"), ctx.as_of,
             ctx.inputs_hash, json.dumps(payload, ensure_ascii=False, default=str),
             json.dumps(ctx.coverage, ensure_ascii=False), MODEL_VERSION, created),
        )
        version_id = int(cursor.lastrowid)
    else:
        version_id = int(row[0])
    payload["context_version"] = version_id
    ctx.context_version = version_id
    conn.execute(
        "UPDATE match_analysis_context_versions SET payload=? WHERE version_id=?",
        (json.dumps(payload, ensure_ascii=False, default=str), version_id),
    )

    conn.execute(
        "INSERT OR REPLACE INTO match_analysis_context"
        "(fixture_key, match_id, competition, as_of, mode, inputs_hash, home_lambda, away_lambda, "
        "payload, coverage_json, model_version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            key, str(ctx.match.get("id") or ""), ctx.match.get("competition"),
            ctx.as_of, ctx.mode, ctx.inputs_hash,
            payload["expected_goals"]["home"], payload["expected_goals"]["away"],
            json.dumps(payload, ensure_ascii=False, default=str),
            json.dumps(ctx.coverage, ensure_ascii=False), MODEL_VERSION, created,
        ),
    )
    conn.commit()


def coverage_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Couverture globale des contextes **persistés** et définition des KPI.

    `contexts` compte les lignes de `match_analysis_context` : une ligne par
    rencontre (dernière version recalculée), pas une ligne par exécution.
    Les analyses de fusion recalculées à la demande (backtest strict, rapport
    `player_fusion_evaluation.json`) examinent une autre population et ne
    doivent jamais être additionnées à ces compteurs. Les deux populations
    sont exposées séparément pour que l'interface ne mélange pas les
    dénominateurs.

    Définitions (identiques backend/frontend) :

    - `contexts_individual` : contextes persistés où le mode fusion est
      `individual_collective` (forces collectives + XI probable complets).
    - `contexts_collective` : mode `collective_only` (données joueurs
      insuffisantes, modèle collectif seul).
    - `contexts_insufficient` : mode `insufficient_data` (moins de 20 résultats
      compatibles avant le coup d'envoi : aucun modèle fiable).
    - `fusion_active` : sous-ensemble des contextes individuels où l'écart de
      capacité entre XI probable et XI de référence est non nul (calculé sur
      le payload persisté, pas recalculé ici).
    """
    rows = conn.execute(
        "SELECT mode, COUNT(*) FROM match_analysis_context GROUP BY mode"
    ).fetchall()
    modes = {str(row[0]): int(row[1]) for row in rows}
    for mode in (MODE_INDIVIDUAL, MODE_COLLECTIVE, MODE_INSUFFICIENT):
        modes.setdefault(mode, 0)

    latest = conn.execute("SELECT MAX(created_at) FROM match_analysis_context").fetchone()[0]
    fusion_active = 0
    for row in conn.execute(
        "SELECT payload FROM match_analysis_context WHERE mode=?", (MODE_INDIVIDUAL,)
    ):
        try:
            payload = json.loads(row[0] or "{}")
        except (TypeError, ValueError):
            continue
        fusion = payload.get("fusion") or {}
        if fusion.get("active") is True:
            fusion_active += 1

    with_players = conn.execute(
        "SELECT COUNT(*) FROM players WHERE canonical_team_id IS NOT NULL AND canonical_team_id <> ''"
    ).fetchone()[0]
    return {
        "population": "match_analysis_context",
        "contexts": sum(modes.values()),
        "modes": modes,
        "contexts_individual": modes[MODE_INDIVIDUAL],
        "contexts_collective": modes[MODE_COLLECTIVE],
        "contexts_insufficient": modes[MODE_INSUFFICIENT],
        "fusion_active": fusion_active,
        "latest_created_at": latest,
        "definitions": {
            "contexts": "Lignes persistées de match_analysis_context (une par rencontre, dernière version).",
            "contexts_individual": "Mode individual_collective : collectif + XI probable complets.",
            "contexts_collective": "Mode collective_only : données joueurs insuffisantes.",
            "contexts_insufficient": "Mode insufficient_data : historique collectif trop faible.",
            "fusion_active": "Contextes individuels dont le delta de capacité XI est non nul.",
        },
        "players_linked_to_team": with_players,
        "lineups_rows": conn.execute("SELECT COUNT(*) FROM lineups").fetchone()[0],
        "availability_rows": conn.execute("SELECT COUNT(*) FROM availability_events").fetchone()[0],
        "predictions_logged": conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0],
        "settled": conn.execute("SELECT COUNT(*) FROM prediction_outcomes").fetchone()[0],
    }
