from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Request
from fastapi.responses import JSONResponse
import secrets
import threading
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.app.analyst import build_report, deterministic_chat_reply
from backend.app.providers import (
    ProviderError, fetch_openligadb_available_leagues,
    fetch_openligadb_matches, fetch_openligadb_season_matches,
)
from backend.app.espn_provider import fetch_espn_fixtures
from fastapi import HTTPException
from backend.app.statsbomb_provider import (
    StatsBombNotFound,
    StatsBombProviderError,
    fetch_competitions,
    fetch_matches,
    fetch_match_analysis,
)
from backend.app.prediction_engine import (
    InsufficientHistoryError,
    build_pre_match_prediction,
    load_all_historical_rows,
    load_relevant_historical_rows,
)

DEFAULT_DB = Path(os.environ.get("MATCHIQ_DB_PATH", Path(__file__).resolve().parent.parent / "matchiq.sqlite3"))
OLLAMA_BASE_URL = os.environ.get("MATCHIQ_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("MATCHIQ_OLLAMA_MODEL", "qwen3:14b")


def connect(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def initialize_db(db_path: Path):
    with connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY,
                competition TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                home_score INTEGER,
                away_score INTEGER,
                data_source TEXT NOT NULL DEFAULT 'unknown',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Historique séparé du calendrier à venir : aucune pollution de /api/matches.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS historical_matches (
                id TEXT PRIMARY KEY,
                competition TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                home_score INTEGER NOT NULL,
                away_score INTEGER NOT NULL,
                data_source TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_historical_matches_kickoff
            ON historical_matches(kickoff)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_historical_matches_teams
            ON historical_matches(home_team, away_team)
        """)
        # Audit non destructif des changements de scores API-Football confirmés.
        # CREATE IF NOT EXISTS ajoute la table aux bases existantes sans toucher aux données.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS match_score_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL,
                competition TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                previous_home_score INTEGER,
                previous_away_score INTEGER,
                new_home_score INTEGER NOT NULL,
                new_away_score INTEGER NOT NULL,
                provider TEXT NOT NULL,
                fixture_status TEXT NOT NULL,
                changed_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_match_score_audit_match_id
            ON match_score_audit(match_id, changed_at)
        """)
        # Les anciennes démos ne doivent jamais être réinsérées.
        conn.execute("DELETE FROM matches WHERE data_source = 'demo'")
        # Socle MatchIQ 2.0 : tables additives, idempotentes.
        try:
            from backend.app.v2.schema import ensure_v2_schema

            ensure_v2_schema(conn)
        except Exception:
            pass


class PredictionRequest(BaseModel):
    home_lambda: float = Field(ge=0, le=8, description="Buts attendus domicile, paramètre de scénario")
    away_lambda: float = Field(ge=0, le=8, description="Buts attendus extérieur, paramètre de scénario")
    max_goals: int = Field(default=8, ge=4, le=12)
    odds_home: Optional[float] = Field(default=None, gt=1, le=1000)
    odds_draw: Optional[float] = Field(default=None, gt=1, le=1000)
    odds_away: Optional[float] = Field(default=None, gt=1, le=1000)


class ValueRequest(BaseModel):
    probability: float = Field(ge=0, le=1)
    odds: float = Field(gt=1, le=1000)


class ReportRequest(BaseModel):
    match_id: str = Field(min_length=1, max_length=100)
    depth: Literal["expert", "maximum"] = "expert"
    behavior: Literal["explain", "rank"] = "explain"
    home_lambda: Optional[float] = Field(default=None, ge=0, le=8)
    away_lambda: Optional[float] = Field(default=None, ge=0, le=8)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(ReportRequest):
    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)
    # Déterministe par défaut : le LLM reste expérimental et doit être demandé.
    mode: Literal["deterministic", "llm"] = "deterministic"



class MultiSourcePreviewRequest(BaseModel):
    days_ahead: int = Field(default=7, ge=1, le=30)
    selected_sources: list[str] = Field(
        default_factory=lambda: [
            "espn",
            "openfootball",
            "football_data_org",
        ],
        min_length=1,
        max_length=5,
    )
    openligadb_shortcuts: list[str] = Field(
        default_factory=list,
        max_length=12,
    )


class MultiSourceApplyRequest(BaseModel):
    plan_id: str = Field(min_length=32, max_length=128)
    allow_partial: bool = False


class OpenLigaSyncRequest(BaseModel):
    league_shortcut: str = Field(default="bl1", min_length=1, max_length=20)
    season: int = Field(default_factory=lambda: datetime.now(timezone.utc).year, ge=1990, le=2100)
    group_order_id: int = Field(default=1, ge=0, le=100, description="Identifiant de journée/groupe OpenLigaDB")


class OpenLigaBulkImportRequest(BaseModel):
    season: int = Field(default_factory=lambda: datetime.now(timezone.utc).year, ge=1990, le=2100)
    league_shortcuts: list[str] = Field(min_length=1, max_length=12, description="Jusqu'à 12 compétitions par import")
    days_ahead: int = Field(default=60, ge=1, le=180)



class OpenFootballHistoryImportRequest(BaseModel):
    seasons: list[str] = Field(
        min_length=1, max_length=12,
        description="Saisons OpenFootball, par exemple 2022-23 et 2023-24",
    )
    competitions: list[str] = Field(
        default_factory=lambda: [
            "en.1", "de.1", "es.1", "it.1", "fr.1", "nl.1", "pt.1"
        ],
        min_length=1, max_length=7,
    )


class OpenFootballEuropeHistoryImportRequest(BaseModel):
    countries: list[str] = Field(
        min_length=1, max_length=6,
        description="Pays du catalogue OpenFootball Europe",
    )
    seasons: list[str] = Field(
        min_length=1, max_length=12,
        description="Saisons disponibles dans le catalogue européen",
    )


class OpenLigaHistoryImportRequest(BaseModel):
    league_shortcuts: list[str] = Field(
        min_length=1, max_length=6,
        description="Jusqu'à 6 compétitions OpenLigaDB par import",
    )
    seasons: list[int] = Field(
        min_length=1, max_length=4,
        description="Jusqu'à 4 saisons à importer",
    )


def poisson_pmf(k: int, lam: float) -> float:
    if k < 0:
        return 0.0
    if lam == 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def predict(
    home_lambda: float,
    away_lambda: float,
    max_goals: int = 8,
    *,
    odds: dict[str, float] | None = None,
):
    """Laboratoire : distribution complète, λ et probabilités séparés des cotes.

    La grille est adaptative (taille pilotée par les λ) ; ``max_goals`` reste
    une borne minimale pour ne pas casser les appels existants. La masse hors
    grille est mesurée, et une distribution conditionnelle n'est jamais
    présentée comme complète.
    """
    from backend.app.v2.goals_model import adaptive_grid

    grid, diagnostics = adaptive_grid(home_lambda, away_lambda, 0.0, min_goals=max_goals)
    total = sum(p for _, _, p in grid)
    if total <= 0:
        raise ValueError("Distribution des scores vide : λ invalide.")

    def probability_where(predicate) -> float:
        return sum(p for h, a, p in grid if predicate(h, a)) / total

    markets = {
        "home_win": probability_where(lambda h, a: h > a),
        "draw": probability_where(lambda h, a: h == a),
        "away_win": probability_where(lambda h, a: h < a),
        "double_chance_1x": probability_where(lambda h, a: h >= a),
        "double_chance_12": probability_where(lambda h, a: h != a),
        "double_chance_x2": probability_where(lambda h, a: h <= a),
        "over_0_5": probability_where(lambda h, a: h + a >= 1),
        "over_1_5": probability_where(lambda h, a: h + a >= 2),
        "over_2_5": probability_where(lambda h, a: h + a >= 3),
        "over_3_5": probability_where(lambda h, a: h + a >= 4),
        "over_4_5": probability_where(lambda h, a: h + a >= 5),
        "under_0_5": probability_where(lambda h, a: h + a < 1),
        "under_1_5": probability_where(lambda h, a: h + a < 2),
        "under_2_5": probability_where(lambda h, a: h + a < 3),
        "under_3_5": probability_where(lambda h, a: h + a < 4),
        "under_4_5": probability_where(lambda h, a: h + a < 5),
        "btts_yes": probability_where(lambda h, a: h >= 1 and a >= 1),
        "btts_no": probability_where(lambda h, a: h == 0 or a == 0),
    }
    top_scores = sorted(
        (
            {"score": f"{h}-{a}", "probability": p / total, "fair_odds": (total / p if p > 0 else None)}
            for h, a, p in grid
        ),
        key=lambda x: x["probability"],
        reverse=True,
    )[:8]

    odds = {key: float(value) for key, value in (odds or {}).items() if value and float(value) > 1.0}
    pricing = {}
    for key in ("home_win", "draw", "away_win", "btts_yes", "btts_no"):
        probability = markets[key]
        entry = {
            "probability": probability,
            "probability_percent": probability * 100.0,
            "fair_odds": (1.0 / probability) if probability > 0 else None,
            "market_odds": odds.get(key),
            "implied_probability": None,
            "edge_probability_points": None,
            "expected_value_per_unit": None,
        }
        if entry["market_odds"]:
            implied = 1.0 / entry["market_odds"]
            entry["implied_probability"] = implied
            entry["edge_probability_points"] = (probability - implied) * 100.0
            entry["expected_value_per_unit"] = probability * entry["market_odds"] - 1.0
        pricing[key] = entry

    complete = diagnostics["status"] == "complete"
    warning = (
        "Simulation exploratoire fondée sur des paramètres saisis manuellement ; "
        "modèle non entraîné ni validé sur des données réelles. λ, probabilité, "
        "cote équitable et EV sont des quantités distinctes : aucune cote de "
        "marché n'est supposée disponible."
    )
    if not complete:
        warning += (
            f" Grille plafonnée à {diagnostics['max_goals']} buts : "
            f"{diagnostics['tail_mass_before_normalisation'] * 100:.6f} % de la masse "
            "est omise ; les probabilités sont conditionnelles à cette grille."
        )
    return {
        "home_win": markets["home_win"],
        "draw": markets["draw"],
        "away_win": markets["away_win"],
        "top_scores": top_scores,
        "market_probabilities": markets,
        "pricing": pricing,
        "model": "independent_poisson_adaptive_grid",
        "inputs": {
            "home_lambda": home_lambda,
            "away_lambda": away_lambda,
            "max_goals_requested": max_goals,
            "max_goals_effective": diagnostics["max_goals"],
        },
        "input_origin": "manual_user_scenario",
        "distribution": diagnostics,
        "grid_mass": diagnostics["covered_mass_before_normalisation"],
        "tail_mass_omitted": diagnostics["tail_mass_before_normalisation"],
        "one_x_two_sum": markets["home_win"] + markets["draw"] + markets["away_win"],
        "warning": warning,
    }


def ollama_status(*, timeout: float = 1.5) -> dict:
    try:
        response = httpx.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=timeout)
        response.raise_for_status()
        data = response.json()
        models = [str(item.get("name", "")) for item in data.get("models", []) if isinstance(item, dict)]
        available = OLLAMA_MODEL in models
        return {
            "provider": "Ollama local", "configured": True, "reachable": True,
            "model": OLLAMA_MODEL, "model_available": available, "models_detected": models,
            "status": "ready" if available else "model_missing",
            "note": "Le modèle est local." if available else "Ollama répond, mais le modèle configuré n'a pas été détecté.",
        }
    except (httpx.HTTPError, ValueError, AttributeError):
        return {
            "provider": "Ollama local", "configured": True, "reachable": False,
            "model": OLLAMA_MODEL, "model_available": False, "models_detected": [],
            "status": "offline", "note": "Ollama n'est pas accessible ; le mode statistique sans LLM reste disponible.",
        }


def _matchiq_build_recent_team_context(match: dict, historical_rows: list[dict], limit: int = 8) -> dict:
    """Describe each team's recent completed results across competitions, without changing model inputs."""
    from backend.app.prediction_engine import _date, _dedupe_historical_rows, _score, _text_key, _historical_row_precedes_target

    kickoff = _date(match.get("kickoff"))
    home_name = str(match.get("home_team") or "Équipe à domicile")
    away_name = str(match.get("away_team") or "Équipe extérieure")
    home_key, away_key = _text_key(home_name), _text_key(away_name)

    def empty_team(name: str) -> dict:
        return {
            "team": name, "matches_used": 0, "form": "", "wins": 0,
            "draws": 0, "losses": 0, "goals_for": 0, "goals_against": 0,
            "recent_matches": [],
        }

    teams = {"home": empty_team(home_name), "away": empty_team(away_name)}
    if kickoff is None or not home_key or not away_key or home_key == away_key:
        return {
            "available": False,
            "scope": "Résultats terminés toutes compétitions confondues, antérieurs au coup d'envoi.",
            "reason": "Date ou identité d'une équipe absente ou invalide.",
            "teams": teams,
            "note": "Ce contexte descriptif est distinct de l'échantillon utilisé par le modèle de prédiction.",
        }

    candidates = []
    try:
        deduped_rows = _dedupe_historical_rows(historical_rows or [])
    except Exception:
        # Fail closed: ne jamais réinjecter des résultats non dédupliqués.
        return {
            "available": False,
            "complete": False,
            "coverage": "error",
            "deduplication_status": "failed",
            "reason": (
                "La déduplication de l'historique a échoué. "
                "Le contexte descriptif est désactivé pour éviter "
                "d'utiliser des résultats potentiellement dupliqués "
                "ou contradictoires."
            ),
            "scope": (
                "Résultats terminés toutes compétitions confondues, "
                "strictement antérieurs au coup d'envoi."
            ),
            "target_date": kickoff.isoformat(),
            "teams": teams,
            "note": (
                "Aucun résultat brut n'a été utilisé après l'échec "
                "du contrôle de qualité historique."
            ),
        }

    for row in deduped_rows:
        date = _date(row.get("kickoff"))
        home_score = _score(row.get("home_score"))
        away_score = _score(row.get("away_score"))
        if (
            not _historical_row_precedes_target(
                row.get("kickoff"), match.get("kickoff")
            )
            or home_score is None
            or away_score is None
        ):
            continue
        hist_home = _text_key(row.get("home_team"))
        hist_away = _text_key(row.get("away_team"))
        if not hist_home or not hist_away or hist_home == hist_away:
            continue
        candidates.append((date, row, hist_home, hist_away, home_score, away_score))

    for side, team_key in (("home", home_key), ("away", away_key)):
        logs = []
        for date, row, hist_home, hist_away, hs, aws in candidates:
            if hist_home == team_key:
                gf, ga = hs, aws
                opponent = str(row.get("away_team") or "Adversaire inconnu")
                venue = "domicile"
            elif hist_away == team_key:
                gf, ga = aws, hs
                opponent = str(row.get("home_team") or "Adversaire inconnu")
                venue = "extérieur"
            else:
                continue
            result = "W" if gf > ga else ("D" if gf == ga else "L")
            logs.append({
                "date": date.isoformat(),
                "competition": str(row.get("competition") or "Compétition inconnue"),
                "opponent": opponent,
                "venue": venue,
                "score_for_against": f"{gf}-{ga}",
                "goals_for": gf,
                "goals_against": ga,
                "result": result,
                "data_source": str(row.get("data_source") or "unknown"),
                "_sort_date": date,
            })
        logs.sort(key=lambda item: item["_sort_date"], reverse=True)
        used = logs[:max(1, min(int(limit), 10))]
        for item in used:
            item.pop("_sort_date", None)
        summary = teams[side]
        summary["recent_matches"] = used
        summary["matches_used"] = len(used)
        summary["form"] = " ".join(item["result"] for item in used)
        summary["wins"] = sum(item["result"] == "W" for item in used)
        summary["draws"] = sum(item["result"] == "D" for item in used)
        summary["losses"] = sum(item["result"] == "L" for item in used)
        summary["goals_for"] = sum(item["goals_for"] for item in used)
        summary["goals_against"] = sum(item["goals_against"] for item in used)

    home_available = bool(teams["home"]["matches_used"])
    away_available = bool(teams["away"]["matches_used"])
    available = home_available or away_available
    complete = home_available and away_available
    coverage = "complete" if complete else ("partial" if available else "none")
    if complete:
        reason = None
    elif available:
        missing = home_name if not home_available else away_name
        reason = f"Historique partiel : aucun résultat reconnu pour {missing}. Vérifier les alias de noms et la couverture des sources."
    else:
        reason = "Aucun résultat historique antérieur au coup d'envoi ne correspond aux noms des deux équipes dans la base locale."

    return {
        "available": available,
        "complete": complete,
        "coverage": coverage,
        "reason": reason,
        "scope": "Résultats terminés toutes compétitions confondues, strictement antérieurs au coup d'envoi.",
        "target_date": kickoff.isoformat(),
        "teams": teams,
        "note": (
            "Contexte descriptif calculé depuis les résultats importés. Ces résultats de championnat et de coupe "
            "ne remplacent pas l'échantillon de compétition strictement filtré du modèle pré-match. "
            "La couverture dépend des données historiques disponibles et de la correspondance des noms d'équipes."
        ),
    }


def _matchiq_recent_team_context_text(context: dict) -> str:
    """Render a compact, transparent recent-results section for the report and local LLM."""
    if not isinstance(context, dict) or not context.get("available"):
        return ""
    lines = [
        "FORME HISTORIQUE DES ÉQUIPES — RÉSULTATS TOUTES COMPÉTITIONS",
        "Périmètre : résultats terminés antérieurs au coup d'envoi, à partir de l'historique local importé.",
    ]
    for side in ("home", "away"):
        team = (context.get("teams") or {}).get(side) or {}
        name = team.get("team") or ("Équipe à domicile" if side == "home" else "Équipe extérieure")
        lines.append(
            f"{name} : {team.get('matches_used', 0)} résultat(s) récent(s) ; "
            f"forme {team.get('form') or 'indisponible'} ; "
            f"buts pour/contre {team.get('goals_for', 0)}/{team.get('goals_against', 0)}."
        )
        for item in (team.get("recent_matches") or [])[:6]:
            lines.append(
                f"- {str(item.get('date') or '')[:10]} | {item.get('competition') or 'Compétition inconnue'} | "
                f"{item.get('venue') or 'lieu inconnu'} vs {item.get('opponent') or 'adversaire inconnu'} | "
                f"score pour/contre {item.get('score_for_against') or '?'} | résultat {item.get('result') or '?'} | "
                f"source {item.get('data_source') or 'unknown'}"
            )
    lines.append(
        "Limite : cette forme est descriptive, basée sur les résultats connus et les noms correspondants. "
        "Elle ne fournit ni xG observés, ni tirs, ni possession, ni informations tactiques ou joueurs. "
        "Elle n'est pas injectée dans l'échantillon restreint servant au calcul des probabilités pré-match."
    )
    return "\n".join(lines)


def _append_unified_context_text(report: dict, context: dict) -> None:
    """Ajoute les faits individuels disponibles sans transformer un XI probable en composition."""
    if not isinstance(context, dict):
        return
    fusion = context.get("fusion") or {}
    xi = fusion.get("xi") or {}
    if not xi:
        return
    lines = [
        "",
        "CONTEXTE INDIVIDUEL — DONNÉES LOCALES DISPONIBLES",
        "Source : statistiques FPL importées, agregées par joueur. Le XI est probable, déduit des minutes et de la fiabilité ; ce n'est pas une composition officielle.",
    ]
    for side, label in (("home", "Domicile"), ("away", "Extérieur")):
        players = (xi.get(side) or {}).get("xi_probable") or []
        if not players:
            continue
        names = []
        for player in players[:11]:
            names.append(
                f"{player.get('name')} ({player.get('position') or 'poste inconnu'}, "
                f"{player.get('minutes', 0)} min, contribution {player.get('contribution')}, "
                f"disponibilité {player.get('availability') or 'inconnue'})"
            )
        lines.append(f"{label} — XI probable : " + " ; ".join(names) + ".")
    coverage = context.get("coverage") or {}
    lines.append(
        f"Couverture : {coverage.get('players_with_contribution', 0)} joueur(s) avec contribution, "
        f"{coverage.get('lineups', 0)} composition(s) officielle(s), "
        f"{coverage.get('availability', 0)} information(s) de disponibilité vérifiée(s)."
    )
    lines.append(
        "Limite : les compositions officielles, blessures et suspensions ne sont pas connectées ; "
        "la contribution est un score interne, pas un xG ni une note de performance."
    )
    old = (
        "Indisponible : aucun effectif, temps de jeu, xG/xA individuel, blessure ou suspension vérifiée "
        "n'est connecté. MatchIQ ne les invente pas."
    )
    new = (
        "Des statistiques individuelles et un XI probable sont disponibles dans la section dédiée. "
        "Les compositions officielles, blessures et suspensions restent indisponibles ; "
        "MatchIQ ne les invente pas."
    )
    report["report_text"] = str(report.get("report_text") or "").replace(old, new)
    report["report_text"] = str(report.get("report_text") or "") + "\n\n" + "\n".join(lines)
    limitations = report.get("limitations")
    if isinstance(limitations, list):
        limitations[:] = [
            "Les statistiques individuelles FPL sont disponibles après leur import du 2026-11-28 ; "
            "elles ne reconstituent pas les informations antérieures à cette date."
            if "statistiques individuelles" in str(item).lower()
            else item
            for item in limitations
        ]


def _with_form_counts_for_llm(model: dict) -> dict:
    """Ajoute des bilans W/D/L calculés en Python sans modifier le rapport source."""
    enriched = dict(model)

    for field in ("home_team_form", "away_team_form"):
        data = model.get(field)
        if not isinstance(data, dict):
            continue

        sequence = str(data.get("form") or "").strip().upper()
        if not sequence or any(letter not in "WDL" for letter in sequence):
            continue

        team_form = dict(data)
        team_form["record_counts"] = {
            "wins": sequence.count("W"),
            "draws": sequence.count("D"),
            "losses": sequence.count("L"),
            "matches_counted": len(sequence),
        }
        enriched[field] = team_form

    return enriched


def _llm_traceability_violation(answer: str, report: dict) -> str | None:
    """Refuse une réponse qui contredit les faits disponibles.

    Le modèle local peut inventer des blessures, des dates ou des décomptes.
    Le contrôle est volontairement conservateur : mieux vaut le mode
    déterministe qu'une affirmation non traçable présentée comme une analyse.
    """
    text = answer.lower()
    context = report.get("unified_context") or {}
    coverage = context.get("coverage") or {}
    allowed_players: set[str] = set()
    xi = ((context.get("fusion") or {}).get("xi") or {})
    for side in ("home", "away"):
        for player in ((xi.get(side) or {}).get("xi_probable") or []):
            if isinstance(player, dict) and player.get("name"):
                allowed_players.add(str(player["name"]).lower())
    if allowed_players:
        for role in ("joueur", "attaquant", "milieu", "défenseur", "gardien"):
            for mention in re.findall(
                rf"\b{role}\s+([A-ZÉÈÀÂÊÎÔÛÇ][\w'’-]+(?:\s+[A-ZÉÈÀÂÊÎÔÛÇ][\w'’-]+)?)",
                answer,
            ):
                candidate = mention.lower().strip(" .,;:!?")
                if not any(candidate in name or name in candidate for name in allowed_players):
                    return f"joueur absent du contexte ({mention})"
    match = report.get("match") or {}
    known_teams = {
        str(match.get("home_team") or "").lower(),
        str(match.get("away_team") or "").lower(),
    }
    known_teams.discard("")
    if known_teams:
        for mention in re.findall(
            r"\b(?:face à|contre|affronte)\s+([A-ZÉÈÀÂÊÎÔÛÇ][\w'’.-]+(?:\s+[A-ZÉÈÀÂÊÎÔÛÇ][\w'’.-]+){0,4})",
            answer,
        ):
            candidate = mention.lower().strip(" .,;:!?")
            if not any(team in candidate or candidate in team for team in known_teams):
                return f"équipe absente de la rencontre ({mention})"
    if not coverage.get("availability"):
        # Une affirmation positive est refusée ; une négation explicite du type
        # « blessure non disponible » ou « sans inventer de blessure » est permise.
        if re.search(
            r"\b(?:est|sont|sera|seront)\s+(?:bless[ée]s?|suspendu(?:e)?s?|absent(?:e)?s?)\b",
            text,
        ):
            return "disponibilité inventée (affirmation positive)"
        if re.search(r"\b(?:blessure|suspension|absence)s?\s*(?:de|d'|:)\s*[a-zéèà]", text):
            return "disponibilité inventée (fait attribué)"
        for phrase in ("aucun blessé", "aucune blessure", "pas de blessure", "aucune absence"):
            if phrase in text:
                sentence = next(
                    (part for part in re.split(r"[.!?]", answer) if phrase in part.lower()),
                    "",
                ).lower()
                if not ("source" in sentence and ("signal" in sentence or "rapport" in sentence)):
                    return f"disponibilité inventée ({phrase})"
    if not coverage.get("lineups"):
        for term in ("4-3-3", "4-2-3-1", "3-5-2", "composition officielle"):
            if term in text:
                return f"composition inventée ({term})"
    for term in ("possession", "pressing", "contre-attaque", "corners", "erreurs de position"):
        if term in text:
            return f"statistique tactique absente ({term})"
    odds = report.get("api_football_odds") or {}
    if any(term in text for term in ("cote fraîche", "cote réelle", "cote actuelle")):
        if odds.get("status") not in ("fresh", "available") or not report.get("real_odds_available"):
            return "cote présentée comme disponible alors que le rapport ne la certifie pas"
    lineup = report.get("lineup_availability") or {}
    consensus = lineup.get("lineup_consensus") or {}
    if consensus.get("status") == "source_conflict" and any(
        term in text for term in ("consensus", "accord entre les sources", "composition confirmée")
    ):
        return "consensus de composition affirmé malgré un conflit de sources"
    if report.get("match", {}).get("home_score") is not None and any(
        term in text for term in ("va se jouer", "match à venir", "probabilités du match")
    ):
        return "match terminé présenté comme à venir"
    if "xg" in text and not any(term in text for term in ("non disponible", "indisponible")):
        return "statistique xG absente du contexte"
    kickoff = str((report.get("match") or {}).get("kickoff") or "")[:10]
    if kickoff:
        for date in re.findall(r"20\d\d-\d\d-\d\d", answer):
            if date != kickoff:
                return f"date erronée ({date} au lieu de {kickoff})"
    model = ((report.get("pre_match_analysis") or {}).get("model") or {})
    expected: dict[str, set[int]] = {"wins": set(), "draws": set(), "losses": set()}
    for side in ("home_team_form", "away_team_form"):
        counts = (model.get(side) or {}).get("record_counts") or {}
        for key in expected:
            if isinstance(counts.get(key), int):
                expected[key].add(counts[key])
    for word, key in (("victoire", "wins"), ("nul", "draws"), ("défaite", "losses")):
        for value in re.findall(rf"(\d+)\s+{word}", text):
            if expected[key] and int(value) not in expected[key]:
                return f"décompte erroné ({value} {word}s, attendu {sorted(expected[key])})"
    if not answer.rstrip().endswith((".", "!", "?", "»")):
        return "réponse tronquée"
    return None


def _matchendirect_source_entry(db_path) -> dict:
    """Entrée `/api/sources/status` pour le connecteur Match en Direct.

    Le connecteur reste désactivé tant qu'aucune autorisation écrite n'est
    enregistrée ; aucun collecteur réseau n'est implémenté.
    """
    from backend.app import matchendirect_provider
    from backend.app.v2.db import connect as _v2_connect

    try:
        with _v2_connect(db_path) as conn:
            state = matchendirect_provider.authorization_state(conn)
    except Exception as exc:  # lecture seule : ne jamais bloquer la liste des sources
        state = {
            "provider": matchendirect_provider.PROVIDER_ID,
            "status": "unknown", "enabled": False,
            "reason": f"état illisible ({type(exc).__name__})",
        }
    info = matchendirect_provider.describe()
    return {
        "id": matchendirect_provider.PROVIDER_ID,
        "name": info["label"],
        "configured": bool(state.get("enabled")),
        "connected": False,
        "status": "disabled_pending_authorization" if not state.get("enabled") else "licensed_ready",
        "authorization": {
            "status": state.get("status"),
            "reference": state.get("reference"),
            "expires_at": state.get("expires_at"),
            "reason": state.get("reason"),
        },
        "collector_implemented": False,
        "coverage": "Préparé : calendriers, résultats, scores. Non autorisé : compositions, statistiques, cotes.",
        "legal": {
            "terms": info["terms"],
            "terms_clause": info["terms_clause"],
            "notice": info["legal_notice"],
        },
        "prepared": info["prepared"],
        "missing": info["missing"],
        "note": "Aucune collecte n'est effectuée : les CGU d'Activaweb exigent une autorisation préalable pour la reproduction des contenus.",
    }


def _compact_recent_context(context: dict | None) -> dict | None:
    if not isinstance(context, dict):
        return None
    teams = {}
    for side in ("home", "away"):
        team = (context.get("teams") or {}).get(side) or {}
        teams[side] = {
            key: team.get(key)
            for key in ("team", "matches_used", "form", "wins", "draws", "losses",
                        "goals_for", "goals_against")
        }
    return {
        "available": context.get("available"),
        "scope": context.get("scope"),
        "target_date": context.get("target_date"),
        "teams": teams,
        "note": "Résultats terminés antérieurs au coup d'envoi ; aucune date de match individuelle n'est transmise au modèle.",
    }


def _compact_unified_context(context: dict | None) -> dict | None:
    if not isinstance(context, dict):
        return None
    fusion = context.get("fusion") or {}
    xi = fusion.get("xi") or {}
    compact_xi = {}
    for side in ("home", "away"):
        players = (xi.get(side) or {}).get("xi_probable") or []
        compact_xi[side] = [
            {
                "name": player.get("name"),
                "position": player.get("position"),
                "minutes": player.get("minutes"),
                "matches": player.get("matches"),
                "contribution": player.get("contribution"),
                "start_probability": player.get("start_probability"),
                "availability": player.get("availability"),
            }
            for player in players[:11]
        ]
    return {
        "mode": context.get("mode"),
        "as_of": context.get("as_of"),
        "coverage": context.get("coverage"),
        "fusion": {
            "active": fusion.get("active"),
            "reason": fusion.get("reason"),
            "delta_attack_home": fusion.get("delta_attack_home"),
            "delta_attack_away": fusion.get("delta_attack_away"),
            "xi_status": "probable, pas une composition officielle",
        },
        "home_strength": context.get("home_strength"),
        "away_strength": context.get("away_strength"),
        "expected_goals": context.get("expected_goals"),
        "xi_probable": compact_xi,
        "availability": context.get("availability"),
        "notes": context.get("notes"),
    }


def _factuality_envelope(report: dict) -> dict:
    """Associe les sections du rapport à leur source et à leur statut.

    Ce n'est pas une preuve de vérité : c'est la liste des faits que le LLM a
    le droit de reprendre, avec leur provenance et ce qui reste inconnu.
    """
    match = report.get("match") or {}
    context = report.get("unified_context") or {}
    coverage = context.get("coverage") or {}
    auto = report.get("pre_match_analysis") or {}
    model = auto.get("model") if isinstance(auto, dict) else None
    lineup = report.get("lineup_availability") or {}
    odds = report.get("api_football_odds") or {}
    bookmaker = report.get("strikerapi_bookmaker_odds") or {}
    limitations = report.get("limitations") or []
    sections = [
        {
            "section": "identité de la rencontre",
            "status": "available" if match.get("id") else "unavailable",
            "source": "table matches",
            "facts": {
                "match_id": match.get("id"), "competition": match.get("competition"),
                "home_team": match.get("home_team"), "away_team": match.get("away_team"),
                "kickoff": match.get("kickoff"), "scores": [match.get("home_score"), match.get("away_score")],
            },
        },
        {
            "section": "forme récente",
            "status": "available" if isinstance(model, dict) else "unavailable",
            "source": "pre_match_analysis.model (résultats terminés antérieurs au coup d'envoi)",
            "facts": {
                "home": (model or {}).get("home_team_form"),
                "away": (model or {}).get("away_team_form"),
            } if isinstance(model, dict) else None,
        },
        {
            "section": "probabilités 1N2",
            "status": "experimental_uncalibrated" if isinstance(model, dict) else "unavailable",
            "source": "prediction_engine.build_pre_match_prediction",
            "facts": {
                "expected_goals": auto.get("model", {}).get("expected_goals_home") if isinstance(auto, dict) else None,
                "probabilities": auto.get("market_probabilities") if isinstance(auto, dict) else None,
                "calibration": "non validée",
            },
        },
        {
            "section": "contexte individuel",
            "status": context.get("mode") or "unavailable",
            "source": "unified_context / player_match_stats",
            "facts": {
                "players_with_contribution": coverage.get("players_with_contribution"),
                "lineups": coverage.get("lineups"),
                "availability": coverage.get("availability"),
                "xi_status": "probable, jamais officiel",
            },
        },
        {
            "section": "compositions et absences",
            "status": "unknown" if not coverage.get("lineups") and not coverage.get("availability") else "partial",
            "source": "lineup_availability",
            "facts": {
                "lineups_official": coverage.get("lineups", 0),
                "availability_verified": coverage.get("availability", 0),
                "lineup_status": lineup.get("status"),
            },
        },
        {
            "section": "cotes",
            "status": odds.get("status") or bookmaker.get("status") or "unavailable",
            "source": "api_football_odds / strikerapi_bookmaker_odds",
            "facts": {
                "real_odds_available": bool(report.get("real_odds_available")),
                "odds_observed_at": odds.get("observed_at"),
                "bookmaker_observed_at": bookmaker.get("observed_at"),
            },
        },
        {
            "section": "limites",
            "status": "available",
            "source": "rapport MatchIQ",
            "facts": limitations,
        },
    ]
    return {
        "status": "envelope_only",
        "sections": sections,
        "rule": "Le LLM ne peut reprendre que ces faits ; toute section unknown/unavailable doit rester présentée comme inconnue.",
    }


def ask_ollama(message: str, report: dict, history: list[dict]) -> str:
    system = (
        "Tu es MatchIQ Analyste, un interlocuteur football francophone naturel, "
        "attentif et pédagogique. Tu échanges avec l'utilisateur comme dans une "
        "conversation : réponds à sa question précise, prends en compte ses messages "
        "précédents et évite de répéter systématiquement tout le rapport. "
        "Tu peux expliquer, comparer, approfondir ou résumer les analyses. "
        "Le contexte structuré transmis est ta seule base factuelle sur les matchs. "
        "Distingue toujours les faits observés, les calculs du modèle et les hypothèses. "
        "Quand l'analyse pré-match est disponible, utilise ses probabilités et ses "
        "marchés pour expliquer ton raisonnement. Si elle est indisponible, explique "
        "pourquoi au lieu d'inventer des chiffres. Quand recent_team_context est disponible, "
        "utilise ses résultats observés pour décrire la forme récente des deux équipes. "
        "Distingue explicitement ce contexte toutes compétitions de l'échantillon restreint "
        "utilisé pour calculer les probabilités du modèle. "
        "Pour les bilans victoires/nuls/défaites, utilise exclusivement les compteurs "
        "record_counts fournis dans home_team_form et away_team_form. Ne recompte pas "
        "la séquence de forme toi-même. Si les compteurs sont absents, présente la "
        "séquence sans inventer de décompte. "
        "Le modèle statistique actuel est expérimental et non calibré. "
        "Le résultat le plus probable n'est pas forcément le pari de meilleure valeur. "
        "Quand strikerapi_team_stats.status=available, utilise les moyennes saisonnières par équipe comme contexte descriptif, "
        "avec leur nombre de matchs et leur saison ; elles ne sont pas des statistiques du match à venir. "
        "Quand strikerapi_bookmaker_odds.status=fresh, compare uniquement les lignes datées par bookmaker et distingue ouverture/clôture. "
        "Quand strikerapi_match_stats.status=available, utilise les statistiques observées uniquement pour le match exact indiqué ; "
        "précise si elles sont historiques et ne les extrapole jamais à un match futur ou à l’effectif actuel. "
        "Quand strikerapi_odds indique status=fresh, utilise les cotes décimales "
        "1N2 et leur horodatage ; précise qu'il s'agit de médianes agrégées, "
        "pas du prix individuel de chaque bookmaker. "
        "Quand lineup_availability est présent, utilise uniquement ses faits vérifiés. "
        "Distingue composition publiée par une source et accord entre plusieurs sources. "
        "Si lineup_consensus.status=source_conflict, expose la divergence sans choisir arbitrairement. "
        "Quand absences.status=none_reported ou unavailable, ne dis jamais qu'aucun joueur n'est blessé : "
        "dis seulement qu'aucune absence n'a été renvoyée par les sources consultées. "
        "Une absence confirmée par plusieurs sources doit être distinguée d'un signalement isolé. "
        "Priorité aux sources gratuites KickoffAPI puis API-Football ; StrikerAPI est manuel uniquement. "
        "Quand api_football_odds.status=fresh, utilise les cotes 1N2 du cache local "
        "et leur horodatage. Si betting_assessment.action=NO_VALUE_BET_RECOMMENDATION, "
        "ne présente jamais un rendement exploratoire comme un pari recommandé. "
        "Même avec des cotes réelles, les probabilités du modèle MatchIQ sont "
        "expérimentales et non calibrées : ne déclare pas une value bet vérifiée "
        "ni une rentabilité prouvée. Sans cote fraîche correspondante, ne prétends "
        "jamais qu'une cote réelle est disponible. N'invente ni blessure, ni "
        "composition, ni statistique, ni cote. Ne garantis jamais un gain. "
        "Explique les risques et les limites simplement. "
        "RÈGLES STRICTES DE TRAÇABILITÉ : recopie les lignes de fait_certifie sans modifier "
        "les chiffres, la date ou les noms. La date du match est match.kickoff ; n'utilise jamais "
        "la date de génération du rapport. N'affirme jamais un style de jeu, une possession, "
        "des fautes, des erreurs de position, une qualité tactique ou une intention d'entraîneur "
        "si le contexte ne contient pas la statistique correspondante. N'invente aucun match, "
        "adversaire, joueur, blessure, composition, cote ou résultat. N'utilise que les noms "
        "de joueurs présents dans unified_context.xi_probable. Reprends exactement les "
        "record_counts fournis ; ne recompte jamais une séquence de forme. Quand une information "
        "manque, écris explicitement « non disponible ». Ne classe pas un joueur dans un autre "
        "poste que celui fourni et ne le répète pas dans deux postes. Réponds en 450 mots "
        "maximum, avec une conclusion qui s'achève. Les phrases du rapport qui disent "
        "« indisponible » ne doivent pas être contredites. "
        "Réponds en français, naturellement et sans jargon inutile."
    )

    auto = report.get("pre_match_analysis")
    if isinstance(auto, dict) and isinstance(auto.get("model"), dict):
        compact_auto = {
            "status": "available",
            "match": auto.get("match"),
            "model": _with_form_counts_for_llm(auto.get("model")) if isinstance(auto.get("model"), dict) else auto.get("model"),
            "market_probabilities": auto.get("market_probabilities"),
            "markets": [
                {
                    "market": item.get("market"),
                    "label": item.get("label"),
                    "probability_percent": item.get("probability_percent"),
                    "fair_odds_no_margin": item.get("fair_odds_no_margin"),
                    "real_odds": item.get("real_odds"),
                }
                for item in (auto.get("markets") or [])[:40]
            ],
            "most_likely_1x2": auto.get("most_likely_1x2"),
            "scoreline_probabilities": (auto.get("scoreline_probabilities") or [])[:8],
            "asian_handicaps": (auto.get("asian_handicaps") or [])[:12],
            "bet_builder_candidates": auto.get("bet_builder_candidates"),
            "explanation": auto.get("explanation"),
            "limitations": auto.get("limitations"),
            "betting_assessment": auto.get("betting_assessment"),
            "market_catalog": auto.get("market_catalog"),
        }
    else:
        compact_auto = {
            "status": "unavailable",
            "reason": (
                auto.get("reason")
                if isinstance(auto, dict)
                else "Aucune analyse pré-match automatique disponible."
            ),
        }

    fact_sheet = []
    match_info = report.get("match") or {}
    if match_info:
        fact_sheet.append(
            f"Rencontre : {match_info.get('home_team')} — {match_info.get('away_team')} ; "
            f"compétition {match_info.get('competition')} ; coup d'envoi exact {match_info.get('kickoff')}."
        )
    for side, label in (("home_team_form", "Domicile"), ("away_team_form", "Extérieur")):
        form = ((compact_auto.get("model") or {}).get(side) or {})
        counts = form.get("record_counts") or {}
        if counts:
            fact_sheet.append(
                f"{label} {form.get('team') or ''} : forme {form.get('form')} ; "
                f"{counts.get('wins')} victoires, {counts.get('draws')} nuls, "
                f"{counts.get('losses')} défaites sur {counts.get('matches_counted')} matchs ; "
                f"buts pour/contre {form.get('goals_for_avg')} / {form.get('goals_against_avg')} par match."
            )
    if isinstance(compact_auto.get("market_probabilities"), dict):
        probabilities = compact_auto["market_probabilities"]
        fact_sheet.append(
            f"Probabilités du modèle : domicile {probabilities.get('home_win')}, "
            f"nul {probabilities.get('draw')}, extérieur {probabilities.get('away_win')}."
        )
    if isinstance(compact_auto.get("model"), dict):
        fact_sheet.append(
            f"Buts attendus : {compact_auto['model'].get('expected_goals_home')} — "
            f"{compact_auto['model'].get('expected_goals_away')}."
        )
    fact_sheet.append(
        "Analyse tactique, possession, fautes, erreurs de position, intentions : NON DISPONIBLES. "
        "Compositions officielles, blessures et suspensions : NON DISPONIBLES."
    )

    compact_report = {
        "match": report.get("match"),
        "fait_certifie": fact_sheet,
        "source_label": report.get("source_label"),
        "manual_scenario": report.get("prediction"),
        "pre_match_analysis": compact_auto,
        "markets": report.get("markets"),
        "limitations": report.get("limitations"),
        "depth": report.get("depth"),
        "behavior": report.get("behavior"),
        "recent_team_context": _compact_recent_context(report.get("recent_team_context")),
        "unified_context": _compact_unified_context(report.get("unified_context")),
        "strikerapi_automation": report.get("strikerapi_automation"),
        "strikerapi_odds": report.get("strikerapi_odds"),
        "strikerapi_bookmaker_odds": report.get("strikerapi_bookmaker_odds"),
        "strikerapi_team_stats": report.get("strikerapi_team_stats"),
        "api_football_odds": report.get("api_football_odds"),
        "strikerapi_match_stats": report.get("strikerapi_match_stats"),
        "lineup_availability": report.get("lineup_availability"),
        "real_odds_available": report.get("real_odds_available", False),
        "report_text": re.sub(r"\b20\d\d-\d\d-\d\d\b", "[date omise]", str(report.get("report_text") or ""))[-6000:],
    }

    messages = [{
        "role": "system",
        "content": (
            system
            + "\nContexte structuré MatchIQ :\n"
            + json.dumps(compact_report, ensure_ascii=False)
        ),
    }]
    for turn in history[-8:]:
        if turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str):
            messages.append({
                "role": turn["role"],
                "content": turn["content"][:4000],
            })
    messages.append({"role": "user", "content": message})

    try:
        response = httpx.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json={"model": OLLAMA_MODEL, "messages": messages, "stream": False,
                  "think": False,
                  "options": {"temperature": 0.0, "num_predict": 900}},
            timeout=120.0,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload.get("message", {}).get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Réponse vide du modèle local")
        return content.strip()
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
        raise RuntimeError(f"Le modèle local n'a pas pu répondre ({type(exc).__name__}).") from exc


def create_app(db_path: Optional[Path] = None) -> FastAPI:
    path = Path(db_path) if db_path else DEFAULT_DB
    initialize_db(path)
    app = FastAPI(
        title="MatchIQ API",
        version="0.3.0",
        description="API locale MatchIQ : calendriers externes importés, analyse exploratoire et limites de données explicites.",
    )

    app.state.db_path = path
    from backend.app.player_knowledge import router as player_knowledge_router
    app.include_router(player_knowledge_router)
    from backend.app.betting_simulation import router as betting_simulation_router
    app.include_router(betting_simulation_router)
    from backend.app.player_knowledge_api_football import router as api_football_player_router
    app.include_router(api_football_player_router)
    from backend.app.rankings import router as rankings_router
    app.include_router(rankings_router)
    from backend.app.sportapi_standings import router as sportapi_standings_router
    app.include_router(sportapi_standings_router)
    from backend.app.official_standings import router as official_standings_router
    app.include_router(official_standings_router)
    from backend.app.v4.router import router as v4_router
    app.include_router(v4_router)
    app.state.multisource_pending_plans = {}
    app.state.multisource_pending_lock = threading.RLock()
    app.state.multisource_plan_ttl_seconds = 600

    def prune_multisource_pending_plans():
        now = datetime.now(timezone.utc)
        pending = app.state.multisource_pending_plans

        expired = [
            plan_id
            for plan_id, entry in pending.items()
            if entry["expires_at"] <= now
        ]
        for plan_id in expired:
            pending.pop(plan_id, None)

        while len(pending) > 20:
            oldest = min(
                pending,
                key=lambda key: pending[key]["created_at"],
            )
            pending.pop(oldest, None)


    # MATCHIQ_PUBLIC_ADMIN_GUARD_V1
    @app.middleware("http")
    async def protect_public_import_routes(request: Request, call_next):
        protected_paths = {
            "/api/sources/espn/refresh",
            "/api/sources/openligadb/import-history",
            "/api/sources/openligadb/import-upcoming",
            "/api/sources/openligadb/sync",
            "/api/sources/football-data-org/refresh",
            "/api/sources/api-football/odds/refresh",
            "/api/sources/multisource/preview",
            "/api/sources/multisource/apply",
            "/api/sources/openfootball/import-history",
            "/api/sources/openfootball/europe/import-history",
        }
        if (
            os.environ.get("MATCHIQ_PUBLIC_MODE") == "1"
            and request.method == "POST"
            and request.url.path in protected_paths
        ):
            expected = os.environ.get("MATCHIQ_ADMIN_TOKEN", "")
            supplied = request.headers.get("x-matchiq-admin", "")
            if not expected or not secrets.compare_digest(supplied, expected):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Opération réservée à l'administrateur."},
                )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5500", "http://localhost:5500", "null", "http://127.0.0.1:8080", "http://localhost:8080"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    def load_match(match_id: str) -> dict:
        # Priorité aux rencontres normales. L'historique n'est consulté
        # que si l'identifiant demandé n'existe pas dans la table principale.
        with connect(path) as conn:
            row = conn.execute(
                "SELECT * FROM matches WHERE id = ?", (match_id,)
            ).fetchone()

            if row is None:
                historical_table = conn.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type='table' AND name='historical_matches'"
                ).fetchone()

                if historical_table is not None:
                    row = conn.execute(
                        "SELECT * FROM historical_matches WHERE id = ?",
                        (match_id,),
                    ).fetchone()

        if row is None:
            raise HTTPException(status_code=404, detail="Match introuvable.")
        return dict(row)

    def make_report(body: ReportRequest) -> dict:
        report_timings: dict[str, float] = {}
        _last_mark = [time.perf_counter()]

        def mark(name: str) -> None:
            now = time.perf_counter()
            report_timings[name] = round((now - _last_mark[0]) * 1000, 3)
            _last_mark[0] = now

        match = load_match(body.match_id)
        mark("load_match")
        if (body.home_lambda is None) != (body.away_lambda is None):
            raise HTTPException(
                status_code=422,
                detail="Renseigne les deux paramètres de buts attendus, ou laisse les deux vides.",
            )

        prediction = (
            predict(body.home_lambda, body.away_lambda)
            if body.home_lambda is not None and body.away_lambda is not None
            else None
        )
        report = build_report(
            match, depth=body.depth, behavior=body.behavior,
            prediction=prediction,
        )
        mark("base_report")
        # Résultats récents toutes compétitions : contexte descriptif séparé du modèle de prédiction.
        report["recent_team_context"] = _matchiq_build_recent_team_context(match, [])
        mark("recent_context_initial")
        report["historical_results_available"] = False
        report["recent_form_available"] = False
        report["historical_team_statistics_available"] = False

        auto = {
            "status": "unavailable",
            "reason": "Match terminé ou historique indisponible.",
        }

        if match.get("home_score") is None and match.get("away_score") is None:
            kickoff = str(match.get("kickoff") or "")
            if kickoff:
                with connect(path) as conn:
                    rows = load_relevant_historical_rows(
                        conn, match.get("competition"), kickoff
                    )
                    context_rows = load_all_historical_rows(conn, kickoff)
                from backend.app.v3.temporal import filter_finished_history

                historical_rows = filter_finished_history(rows, kickoff)
                unified_context = None
                try:
                    from backend.app.v2.unified_context import build_context

                    with connect(path) as context_conn:
                        unified_context = build_context(
                            context_conn, match, persist=False
                        ).as_dict()
                    report["unified_context"] = unified_context
                except Exception:
                    report["unified_context"] = None
                mark("unified_context")
                recent_context = _matchiq_build_recent_team_context(match, context_rows)
                report["recent_team_context"] = recent_context
                report["historical_results_available"] = bool(recent_context.get("available"))
                teams_context = recent_context.get("teams") or {}
                report["recent_form_available"] = bool(
                    (teams_context.get("home") or {}).get("matches_used")
                    and (teams_context.get("away") or {}).get("matches_used")
                )
                report["historical_team_statistics_available"] = bool(recent_context.get("available"))
                context_text = _matchiq_recent_team_context_text(recent_context)
                if context_text:
                    report["report_text"] = report["report_text"].replace(
                        "Indisponible : l'application ne dispose pas encore d'un historique statistique consolidé pour ces équipes (résultats récents contextualisés, tirs, xG, possession ou efficacité). Aucun classement des équipes n'est déduit de leur nom.",
                        "Des résultats historiques récents des équipes sont disponibles dans la section dédiée ci-dessous. Les tirs, xG observés, possession et statistiques avancées ne sont pas connectés. Aucun classement n'est déduit du nom des équipes.",
                    )
                    report["report_text"] = report["report_text"].replace(
                        "Comparaisons historiques : échantillon non disponible, donc aucune tendance historique n'est affirmée.",
                        "Les résultats récents toutes compétitions sont listés à titre descriptif ci-dessous ; ils ne constituent pas une comparaison tactique ou une preuve de performance.",
                    )
                    report["report_text"] += "\n\n" + context_text
                    report["limitations"] = [
                        "La forme récente descriptive repose sur les résultats importés et sur la correspondance des noms d'équipes ; la couverture peut être incomplète.",
                        "Ces résultats multi-compétitions ne remplacent pas l'échantillon requis par le modèle de prédiction pour la compétition du match.",
                        "Les tirs, xG observés, possession et données tactiques ne sont pas connectés.",
                        "Les statistiques individuelles, compositions, blessures et suspensions vérifiées ne sont pas connectées.",
                        "Aucune cote bookmaker réelle et récente n'est connectée.",
                        "Le modèle reste expérimental et non calibré ; aucune rentabilité n'est établie.",
                    ]
                if unified_context:
                    _append_unified_context_text(report, unified_context)
                try:
                    auto = build_pre_match_prediction(
                        match, historical_rows, context=unified_context
                    )
                    report["report_text"] += (
                        "\n\nANALYSE PRÉ-MATCH AUTOMATIQUE — MODÈLE EXPÉRIMENTAL\n"
                        f"Buts attendus : {auto['model']['expected_goals_home']} — "
                        f"{auto['model']['expected_goals_away']}\n"
                        f"Probabilités 1N2 : domicile "
                        f"{auto['market_probabilities']['home_win'] * 100:.1f} %, "
                        f"nul {auto['market_probabilities']['draw'] * 100:.1f} %, "
                        f"extérieur {auto['market_probabilities']['away_win'] * 100:.1f} %.\n"
                        "Modèle non calibré ; aucune cote réelle connectée."
                    )
                except InsufficientHistoryError as exc:
                    auto = {"status": "unavailable", "reason": str(exc)}
                mark("pre_match_analysis")

        report["pre_match_analysis"] = auto

        historical_model = (
            auto.get("model") if isinstance(auto, dict) else None
        )
        if (
            isinstance(historical_model, dict)
            and isinstance(auto.get("market_probabilities"), dict)
        ):
            historical_count = int(
                historical_model.get("historical_results_used") or 0
            )
            home_form = historical_model.get("home_team_form") or {}
            away_form = historical_model.get("away_team_form") or {}

            old_history_message = (
                "Indisponible : l'application ne dispose pas encore d'un "
                "historique statistique consolidé pour ces équipes "
                "(résultats récents contextualisés, tirs, xG, possession "
                "ou efficacité). Aucun classement des équipes n'est "
                "déduit de leur nom."
            )
            new_history_message = (
                f"Historique de résultats utilisé par le moteur : "
                f"{historical_count} résultat(s) terminé(s), de la même "
                "famille de compétition et antérieurs au coup d'envoi. "
                "La forme récente et les estimations de buts reposent sur "
                "ces scores. Les tirs, xG observés, la possession et les "
                "autres statistiques avancées restent indisponibles."
            )
            report["report_text"] = report["report_text"].replace(
                old_history_message, new_history_message
            )

            old_probability_message = (
                "Aucune probabilité de marché n'est calculée : il manque "
                "des paramètres de buts attendus validés par des données. "
                "Les valeurs par défaut ne sont pas assimilées à des données "
                "d'équipe."
            )
            new_probability_message = (
                "Une estimation pré-match exploratoire, basée sur les "
                "résultats historiques antérieurs au coup d'envoi, figure "
                "dans la section d'analyse automatique ci-dessous. "
                "Le modèle n'est pas calibré et ses probabilités ne sont "
                "pas des garanties."
            )
            report["report_text"] = report["report_text"].replace(
                old_probability_message, new_probability_message
            )

            old_maximum_message = (
                "Comparaisons historiques : échantillon non disponible, "
                "donc aucune tendance historique n'est affirmée."
            )
            new_maximum_message = (
                f"Historique exploité : {historical_count} résultat(s) "
                "compatibles antérieurs au coup d'envoi. "
                "Les comparaisons restent limitées aux scores disponibles ; "
                "aucune donnée de tirs, de xG observés ou de tactique "
                "n'est inférée."
            )
            report["report_text"] = report["report_text"].replace(
                old_maximum_message, new_maximum_message
            )

            home_name = (
                (auto.get("match") or {}).get("home_team")
                or report["match"].get("home_team")
                or "Équipe à domicile"
            )
            away_name = (
                (auto.get("match") or {}).get("away_team")
                or report["match"].get("away_team")
                or "Équipe extérieure"
            )

            def form_description(form_data):
                form_string = form_data.get("form") or "indisponible"
                sample_size = form_data.get("matches_used", 0)
                return f"{form_string} ({sample_size} match(s))"

            report["report_text"] += (
                "\n\nDONNÉES HISTORIQUES UTILISÉES"
                f"\nRésultats compatibles utilisés : {historical_count}"
                f"\nForme récente de {home_name} : "
                f"{form_description(home_form)}"
                f"\nForme récente de {away_name} : "
                f"{form_description(away_form)}"
                "\nW = victoire, D = nul, L = défaite ; du plus récent "
                "au plus ancien."
                "\nLes cotes réelles restent absentes. Aucune value bet "
                "n'est confirmée par cette estimation."
            )

            report["historical_results_available"] = historical_count > 0
            report["recent_form_available"] = bool(
                home_form.get("matches_used", 0)
                and away_form.get("matches_used", 0)
            )
            report["historical_team_statistics_available"] = (
                historical_count > 0
            )
            report["advanced_team_statistics_available"] = False
            # Ce champ reste réservé aux statistiques avancées connectées.
            report["statistics_available"] = False

            report["limitations"] = [
                (
                    f"{historical_count} résultat(s) historiques compatibles "
                    "ont été utilisés ; la couverture locale peut être incomplète."
                ),
                (
                    "Les tirs, xG observés, possession et données tactiques "
                    "ne sont pas connectés."
                ),
                (
                    "Les statistiques individuelles, compositions, blessures "
                    "et suspensions vérifiées ne sont pas connectées."
                ),
                "Aucune cote bookmaker réelle et récente n'est connectée.",
                (
                    "Le modèle est expérimental, non calibré et ne prouve "
                    "pas la rentabilité."
                ),
            ]

        # Priorité aux sources gratuites et recoupement des données d'équipe.
        # Les réponses sont liées au match local, mises en cache et conservées par source.
        report["strikerapi_automation"] = _mi_striker_auto_enrich(match, body.depth)
        mark("strikerapi_automation")
        try:
            from backend.app.matchiq_cross_source import enrich_match_data, format_context_for_report
            report["lineup_availability"] = enrich_match_data(match, path, depth=body.depth)
            old_team_limit = "Les statistiques individuelles, compositions, blessures et suspensions vérifiées ne sont pas connectées."
            if isinstance(report.get("limitations"), list):
                report["limitations"] = [x for x in report["limitations"] if x != old_team_limit]
                report["limitations"].append("La disponibilité des compositions et absences dépend de la couverture, de l'actualité et des identifiants effectivement reliés ; consulter le détail des sources ci-dessous.")
            report["report_text"] = str(report.get("report_text") or "") + "\n\n" + format_context_for_report(report["lineup_availability"])
        except Exception as exc:
            report["lineup_availability"] = {
                "status": "error", "message": f"Fusion des sources gratuites indisponible : {type(exc).__name__}.",
                "strikerapi_automatic_calls": 0,
            }
            report["report_text"] = str(report.get("report_text") or "") + "\n\nDONNÉES D'ÉQUIPE : fusion des sources indisponible ; aucune absence ni composition n'est supposée."
        mark("lineup_availability")
        from backend.app.strikerapi_analysis import (
            enrich_report_with_cached_odds,
            enrich_report_with_cached_bookmaker_odds,
            enrich_report_with_cached_team_stats,
            enrich_report_with_cached_game_stats,
        )
        report = enrich_report_with_cached_odds(report, match, path)
        report = enrich_report_with_cached_bookmaker_odds(report, match, path)
        report = enrich_report_with_cached_team_stats(report, match, path)
        report = enrich_report_with_cached_game_stats(report, match, path)
        from backend.app.betting_safety import enrich_report_with_api_football_odds
        report = enrich_report_with_api_football_odds(report, match, path)
        mark("odds_and_cache_enrichment")
        try:
            from backend.app.betting_simulation import get_manual_odds_for_match
            manual_rows = get_manual_odds_for_match(path, str(match.get("id") or body.match_id))
            report["manual_winamax_odds"] = manual_rows
            if manual_rows:
                lines = ["\n\nCAPTURES WINAMAX SAISIES MANUELLEMENT (provenance utilisateur)"]
                for item in manual_rows[:30]:
                    lines.append(
                        f"- {item.get('market')} · {item.get('selection')} {item.get('line') or ''} "
                        f"@ {item.get('decimal_odd')} · capture {item.get('captured_at')} · source manuelle"
                    )
                report["report_text"] = str(report.get("report_text") or "") + "\n".join(lines)
        except Exception:
            report["manual_winamax_odds"] = []
        mark("manual_odds")
        report_timings["total"] = round(sum(report_timings.values()), 3)
        report["generation_timings_ms"] = report_timings
        return report


    @app.post("/api/sources/multisource/preview")
    def multisource_preview(body: MultiSourcePreviewRequest):
        from backend.app.matchiq_orchestrator import SOURCE_NAMES
        from backend.app.matchiq_sync import (
            SyncPreparationError,
            prepare_upcoming_sync_preview,
        )

        selected = list(dict.fromkeys(
            value.strip().lower()
            for value in body.selected_sources
        ))

        unknown = set(selected) - set(SOURCE_NAMES)
        if unknown:
            raise HTTPException(
                status_code=422,
                detail="Sources inconnues : " + ", ".join(sorted(unknown)),
            )

        if not selected:
            raise HTTPException(
                status_code=422,
                detail="Sélectionne au moins une source.",
            )

        shortcuts = list(dict.fromkeys(
            value.strip().lower()
            for value in body.openligadb_shortcuts
            if value.strip()
        ))

        if "openligadb" in selected and not shortcuts:
            raise HTTPException(
                status_code=422,
                detail=(
                    "OpenLigaDB nécessite une liste explicite "
                    "de league_shortcuts."
                ),
            )

        if "openligadb" not in selected and shortcuts:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Les league_shortcuts ne sont acceptés que "
                    "lorsque OpenLigaDB est sélectionné."
                ),
            )

        try:
            # Le schéma SQLite est vérifié avant tout appel fournisseur.
            plan = prepare_upcoming_sync_preview(
                path,
                days_ahead=body.days_ahead,
                selected_sources=set(selected),
                openligadb_shortcuts=shortcuts or None,
            )
        except SyncPreparationError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

        metadata = plan.get("sync_metadata") or {}
        blocked = []

        for key, label in (
            ("ambiguous", "Rencontres ambiguës"),
            ("invalid", "Entrées invalides"),
            ("duplicates", "Entrées dupliquées"),
        ):
            count = len(plan.get(key) or [])
            if count:
                blocked.append(f"{label} : {count}")

        if not metadata.get("persistable"):
            blocked.append(
                "La collecte ne contient aucune donnée persistable."
            )

        can_apply = not blocked

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(
            seconds=app.state.multisource_plan_ttl_seconds
        )
        plan_id = secrets.token_urlsafe(32)

        group_preview = []

        for group in plan.get("groups", []):
            merged = group.get("merged") or {}

            links = (
                group.get("source_links_to_register") or []
            ) + (
                group.get("source_links_to_update") or []
            )

            group_preview.append({
                "action": group.get("action"),
                "match_id": group.get("match_id"),
                "match": {
                    key: merged.get(key)
                    for key in (
                        "competition",
                        "home_team",
                        "away_team",
                        "kickoff",
                        "home_score",
                        "away_score",
                        "data_source",
                    )
                },
                "sources": sorted({
                    str(link.get("source"))
                    for link in links
                    if link.get("source")
                }),
                "candidate_score_updates": (
                    group.get("candidate_updates") or {}
                ),
                "source_conflicts": (
                    group.get("source_conflicts") or []
                ),
            })

        with app.state.multisource_pending_lock:
            prune_multisource_pending_plans()

            app.state.multisource_pending_plans[plan_id] = {
                "plan": plan,
                "created_at": now,
                "expires_at": expires_at,
                "can_apply": can_apply,
            }

            prune_multisource_pending_plans()

        return {
            "status": metadata.get("status"),
            "plan_id": plan_id,
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "expires_in_seconds": app.state.multisource_plan_ttl_seconds,
            "can_apply": can_apply,
            "blocking_reasons": blocked,
            "collection": metadata,
            "summary": plan.get("summary") or {},
            "groups": group_preview,
            "persisted": False,
            "note": (
                "Aperçu conservé temporairement en mémoire. "
                "Aucune écriture SQLite n'a été effectuée."
            ),
        }

    @app.post("/api/sources/multisource/apply")
    def multisource_apply(body: MultiSourceApplyRequest):
        from backend.app.matchiq_sync import (
            CollectionNotPersistableError,
            PartialCollectionApprovalRequired,
            SyncPreparationError,
            apply_sync_plan,
        )
        from backend.app.matchiq_persistence import (
            PersistenceError,
            StaleReconciliationPlanError,
        )

        with app.state.multisource_pending_lock:
            prune_multisource_pending_plans()

            entry = app.state.multisource_pending_plans.get(body.plan_id)

            if entry is None:
                raise HTTPException(
                    status_code=404,
                    detail="Aperçu inconnu, expiré ou déjà utilisé.",
                )

            if not entry["can_apply"]:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Cet aperçu contient des éléments non validables."
                    ),
                )

            metadata = entry["plan"].get("sync_metadata") or {}

            if (
                metadata.get("status") == "partial"
                and not body.allow_partial
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Collecte partielle : confirme explicitement "
                        "avec allow_partial=true."
                    ),
                )

            # Le plan devient inutilisable après cette tentative.
            plan = entry["plan"]
            app.state.multisource_pending_plans.pop(body.plan_id, None)

        try:
            result = apply_sync_plan(
                path,
                plan,
                dry_run=False,
                allow_partial=body.allow_partial,
            )
        except PartialCollectionApprovalRequired as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except CollectionNotPersistableError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except StaleReconciliationPlanError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except SyncPreparationError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except PersistenceError as exc:
            raise HTTPException(status_code=500, detail=str(exc))

        return {
            **result,
            "plan_id": body.plan_id,
            "note": (
                "Persistance terminée. La sauvegarde SQLite a été "
                "créée et vérifiée avant la transaction."
            ),
        }

    @app.get("/health")
    def health():
        from backend.app.strikerapi_analysis import cached_source_status
        source_state = cached_source_status(path)
        with connect(path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM matches WHERE data_source IN "
                "('espn', 'openligadb', 'openfootball')"
            ).fetchone()[0]
        connected = count > 0
        return {
            "status": "ok",
            "app": "MatchIQ",
            "mode": "live-sources" if connected else "awaiting-real-data",
            "live_data_connected": connected,
            "analyst_module": True,
            "real_odds_connected": source_state["odds"]["connected"],
            "player_stats_connected": source_state["player_stats"]["connected"],
        }

    @app.get("/api/matches")
    def list_matches(
        competition: Optional[str] = Query(default=None),
        data_source: Optional[str] = Query(default=None),
        limit: Optional[int] = Query(default=None, ge=1, le=5000,
                                     description="Pagination optionnelle ; absent = tout"),
        offset: int = Query(default=0, ge=0),
    ):
        query = "SELECT * FROM matches"
        clauses = []
        params: list[str] = []
        if competition:
            clauses.append("competition = ?")
            params.append(competition)
        if data_source:
            clauses.append("data_source = ?")
            params.append(data_source)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY kickoff ASC"
        with connect(path) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM (" + query + ")", params
            ).fetchone()[0]
            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params = [*params, limit, offset]
            rows = conn.execute(query, params).fetchall()
        items = [dict(row) for row in rows]
        sources = sorted({str(row.get("data_source") or "unknown") for row in items})
        if not items:
            data_mode = "empty"
        elif sources == ["demo"]:
            data_mode = "demo"
        elif "demo" in sources:
            data_mode = "mixed"
        else:
            data_mode = "live"
        return {
            "items": items,
            "count": len(items),
            "total": total,
            "limit": limit,
            "offset": offset,
            "data_mode": data_mode,
            "sources": sources,
            "note": (
                "Pagination optionnelle : sans `limit`, la réponse reste complète "
                "pour compatibilité avec l'interface. `total` compte toujours tout."
            ),
        }

    @app.post("/api/predictions")
    def make_prediction(body: PredictionRequest):
        # Les cotes éventuelles sont saisies par l'utilisateur et restent
        # distinctes des probabilités du modèle : l'EV n'est calculée que si
        # une cote de marché est réellement fournie.
        odds = {
            "home_win": body.odds_home,
            "draw": body.odds_draw,
            "away_win": body.odds_away,
        }
        return predict(
            body.home_lambda,
            body.away_lambda,
            body.max_goals,
            odds={key: value for key, value in odds.items() if value is not None},
        )

    @app.post("/api/value")
    def value_calculation(body: ValueRequest):
        implied = 1.0 / body.odds
        ev_per_unit = body.probability * body.odds - 1.0
        return {
            "implied_probability": implied,
            "estimated_probability": body.probability,
            "fair_odds": (1.0 / body.probability) if body.probability > 0 else None,
            "edge_percentage_points": (body.probability - implied) * 100,
            "expected_value_per_unit": ev_per_unit,
            "positive_theoretical_edge": ev_per_unit > 0,
            "warning": "Calcul théorique seulement : la cote n'est pas vérifiée ici et la qualité de la probabilité n'est pas garantie.",
        }

    @app.get("/api/analyst/health")
    def analyst_health():
        from backend.app.strikerapi_analysis import cached_source_status

        local_ai = ollama_status()
        try:
            with connect(path) as conn:
                historical_results_count = conn.execute(
                    """SELECT COUNT(*) FROM historical_matches
                       WHERE home_score IS NOT NULL
                         AND away_score IS NOT NULL"""
                ).fetchone()[0]
        except sqlite3.Error:
            historical_results_count = 0

        source_state = cached_source_status(path)
        return {
            "status": "ok",
            "module": "MatchIQ Analyste IA",
            "local_ai": local_ai,
            "deterministic_fallback": True,
            "real_odds_connected": source_state["odds"]["connected"],
            "player_statistics_connected": source_state["player_stats"]["connected"],
            "historical_team_statistics_connected": historical_results_count > 0,
            "historical_results_available": historical_results_count > 0,
            "historical_results_count": historical_results_count,
            "advanced_team_statistics_connected": source_state["match_stats"]["connected"],
            "source_details": source_state,
        }

    @app.get("/api/sources/status")
    def sources_status():
        from backend.app.strikerapi_analysis import cached_source_status
        from backend.app.strikerapi_automation import AUTOMATIC_ENRICHMENT_ENABLED

        source_state = cached_source_status(path)
        from backend.app import kickoffapi_provider, api_football_provider
        kickoff_configured = kickoffapi_provider.is_configured()
        api_football_configured = api_football_provider.is_configured()
        kickoff_usage = kickoffapi_provider.local_usage_status()
        return {
            "sources": [
                {
                    "id": "sqlite", "name": "SQLite local · cache MatchIQ",
                    "configured": True, "connected": True, "status": "ready",
                    "coverage": "Rencontres, liens d'identifiants inter-sources, compositions et absences déjà collectées",
                    "note": "Première source consultée ; les résultats conservés sont réutilisés selon leur durée de fraîcheur.",
                },
                {
                    "id": "kickoffapi", "name": "KickoffAPI v2 · gratuit en priorité",
                    "configured": kickoff_configured,
                    "connected": None,
                    "status": "configured_not_yet_tested" if kickoff_configured else "not_configured",
                    "coverage": "Fixtures, compositions, indisponibilités et statistiques selon couverture source/plan",
                    "local_budget": kickoff_usage,
                    "note": f"Clé côté serveur ; compteur local {kickoff_usage['requests_used_by_matchiq']}/{kickoff_usage['local_daily_limit']} utilisé(s), {kickoff_usage['requests_remaining_for_matchiq']} restant(s), 20 requêtes conservées en réserve. Connexion réelle à tester.",
                },
                {
                    "id": "api_football_team_data", "name": "API-Football · gratuit selon ton forfait",
                    "configured": api_football_configured,
                    "connected": None,
                    "status": "configured_not_yet_tested" if api_football_configured else "not_configured",
                    "coverage": "Lineups et Injuries selon couverture compétition/saison et quota",
                    "note": "Secours et recoupement ; identifiant fournisseur relié au match canonique uniquement si la correspondance est stricte et non ambiguë.",
                },
                {
                    "id": "openligadb", "name": "OpenLigaDB · gratuit",
                    "configured": True, "connected": None, "status": "available_for_manual_import",
                    "coverage": "Calendrier, équipes, date et score final selon disponibilité",
                    "note": "Source de calendrier ; pas de compositions ou de cotes bookmaker complètes.",
                },
                {"id": "ollama", "name": "Ollama local", **ollama_status()},
                {"id": "odds", "name": "Cotes bookmaker", **source_state["odds"]},
                {"id": "player_stats", "name": "Statistiques joueurs", **source_state["player_stats"]},
                {"id": "match_stats", "name": "Statistiques avancées (cache StrikerAPI existant)", **source_state["match_stats"]},
                {
                    "id": "strikerapi",
                    "name": "StrikerAPI · enrichissement automatique à la demande",
                    **source_state["strikerapi"],
                    "automatic_calls": bool(
                        source_state["strikerapi"].get("configured")
                        and AUTOMATIC_ENRICHMENT_ENABLED
                    ),
                    "automatic_enrichment_enabled": bool(AUTOMATIC_ENRICHMENT_ENABLED),
                    "automatic_mode": "on_report_match_analysis_and_chat_request",
                    "note": "Un rapport, une analyse de match ou une discussion qui construit un rapport peut déclencher un enrichissement pour un match éligible. Cache, budget, réserve et anti-répétition restent obligatoires. Saisie manuelle Winamax indépendante.",
                },
                _matchendirect_source_entry(path),
            ]
        }

    @app.get("/api/sources/matchendirect/status")
    def matchendirect_source_status():
        """État du connecteur Match en Direct : désactivé sans autorisation écrite."""
        return _matchendirect_source_entry(path)

    @app.get("/api/sources/openligadb/leagues")
    def openligadb_leagues(season: int = Query(default_factory=lambda: datetime.now(timezone.utc).year, ge=1990, le=2100)):
        """Discover the competitions that OpenLigaDB advertises for a season."""
        try:
            leagues = fetch_openligadb_available_leagues(season)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "status": "ok", "source": "OpenLigaDB", "season": season,
            "count": len(leagues), "items": leagues,
            "note": "Le catalogue dépend de la couverture communautaire d'OpenLigaDB. Une compétition listée ne garantit ni toutes les rencontres ni des cotes de bookmaker.",
        }

    def parse_provider_datetime(raw: str) -> datetime | None:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            return None


    @app.get("/api/sources/statsbomb/status")
    def statsbomb_source_status():
        try:
            catalogue = fetch_competitions()
            return {
                "id": "statsbomb_open_data",
                "name": "StatsBomb Open Data",
                "configured": True,
                "connected": True,
                "status": "ready",
                "coverage": "Compétitions, saisons et matchs historiques publiés dans le dépôt public",
                "available_competition_seasons": catalogue["count"],
                "source_url": "https://github.com/hudl/open-data",
                "note": "Jeu historique sélectionné ; ce n'est pas un flux live exhaustif.",
            }
        except StatsBombProviderError as exc:
            return {
                "id": "statsbomb_open_data",
                "name": "StatsBomb Open Data",
                "configured": True,
                "connected": False,
                "status": "unavailable",
                "source_url": "https://github.com/hudl/open-data",
                "note": str(exc),
            }

    @app.get("/api/sources/statsbomb/competitions")
    def statsbomb_competitions_route():
        try:
            return fetch_competitions()
        except StatsBombNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except StatsBombProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.get("/api/sources/statsbomb/matches")
    def statsbomb_matches_route(competition_id: int, season_id: int):
        try:
            return fetch_matches(competition_id, season_id)
        except StatsBombNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except StatsBombProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.get("/api/sources/statsbomb/matches/{match_id}/analysis")
    def statsbomb_match_analysis_route(match_id: int):
        try:
            return fetch_match_analysis(match_id)
        except StatsBombNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except StatsBombProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc))


    @app.post("/api/sources/api-football/refresh")
    def refresh_api_football_source(
        days_ahead: int = Query(default=30, ge=1, le=30),
        target_date: str | None = Query(default=None),
    ):
        """Importe les calendriers API-FOOTBALL uniquement si une clé serveur est configurée."""
        import re
        import unicodedata
        from difflib import SequenceMatcher
        from zoneinfo import ZoneInfo
        from backend.app.api_football_provider import (
            ApiFootballConfigurationError, ApiFootballError, fetch_api_football_fixtures,
        )

        try:
            if target_date:
                try:
                    selected_date = datetime.strptime(target_date, "%Y-%m-%d").date()
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="target_date doit respecter YYYY-MM-DD.") from exc
                today_paris = datetime.now(ZoneInfo("Europe/Paris")).date()
                if selected_date < today_paris or selected_date > today_paris + timedelta(days=29):
                    raise HTTPException(status_code=422, detail="target_date doit être comprise entre aujourd'hui et les 30 prochains jours.")
                if selected_date + timedelta(days=days_ahead - 1) > today_paris + timedelta(days=29):
                    raise HTTPException(status_code=422, detail="La fenêtre demandée dépasse les 30 prochains jours.")
                result = fetch_api_football_fixtures(days_ahead=days_ahead, start_date=target_date)
            else:
                result = fetch_api_football_fixtures(days_ahead=days_ahead)
        except ApiFootballConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ApiFootballError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        except Exception as exc:
            import traceback
            traceback.print_exc()
            raise HTTPException(status_code=502, detail=f"Échec API-FOOTBALL ({type(exc).__name__}).") from exc
        if result.get("status") == "error":
            failures = result.get("failures") or ["Erreur API-FOOTBALL."]
            raise HTTPException(status_code=502, detail=str(failures[0]))

        incoming = [dict(item) for item in result.get("items", [])]
        now = datetime.now(timezone.utc).isoformat()
        added = updated = duplicates = 0
        paris = ZoneInfo("Europe/Paris")

        def norm_team(value):
            value = unicodedata.normalize("NFKD", str(value or ""))
            value = "".join(c for c in value if not unicodedata.combining(c))
            value = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
            aliases = {
                "man utd": "manchester united", "man united": "manchester united",
                "man city": "manchester city", "ath madrid": "atletico madrid",
                "atletico de madrid": "atletico madrid", "internazionale": "inter",
                "inter milan": "inter", "paris saint germain": "psg",
                "paris sg": "psg", "bayern munich": "bayern munchen",
                "sporting lisbon": "sporting cp", "spurs": "tottenham",
            }
            value = aliases.get(value, value)
            ignored = {"fc", "cf", "sc", "afc", "ac", "club", "football", "the", "de", "of"}
            return " ".join(token for token in value.split() if token not in ignored)

        def parsed(value):
            try:
                dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (TypeError, ValueError):
                return None

        def same_fixture(left, right):
            if str(left.get("id")) == str(right.get("id")):
                return False
            if str(left.get("data_source") or "") == "api_football":
                return False
            lh, la = norm_team(left.get("home_team")), norm_team(left.get("away_team"))
            rh, ra = norm_team(right.get("home_team")), norm_team(right.get("away_team"))
            if not lh or not la or not rh or not ra:
                return False
            if SequenceMatcher(None, lh, rh).ratio() < 0.84 or SequenceMatcher(None, la, ra).ratio() < 0.84:
                return False
            lt, rt = parsed(left.get("kickoff")), parsed(right.get("kickoff"))
            if not lt or not rt:
                return False
            if lt.astimezone(paris).date() != rt.astimezone(paris).date():
                return False
            return abs((lt - rt).total_seconds()) <= 8 * 60 * 60

        with connect(path) as conn:
            existing_rows = [dict(row) for row in conn.execute(
                "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at FROM matches"
            ).fetchall()]
        before_competitions = {row.get("competition") for row in existing_rows}
        accepted = []
        source_links_to_store = []
        for item in incoming:
            api_fixture_id = str(item.get("id") or "").split(":", 1)[-1]
            same_id = next((row for row in existing_rows if str(row.get("id")) == str(item.get("id"))), None)
            if same_id:
                item["updated_at"] = now
                accepted.append(item)
                source_links_to_store.append((str(item["id"]), api_fixture_id, "same_source_id"))
                existing_rows = [item if str(row.get("id")) == str(item.get("id")) else row for row in existing_rows]
                updated += 1
                continue
            counterpart = next((known for known in existing_rows if same_fixture(item, known)), None)
            if counterpart:
                duplicates += 1
                # Le dédoublonnage historique reste permissif, mais le lien d'identifiants
                # inter-fournisseurs exige une correspondance beaucoup plus stricte et unique.
                strict_candidates = []
                item_home, item_away = norm_team(item.get("home_team")), norm_team(item.get("away_team"))
                item_dt = parsed(item.get("kickoff"))
                for known in existing_rows:
                    if str(known.get("data_source") or "") == "api_football":
                        continue
                    known_home, known_away = norm_team(known.get("home_team")), norm_team(known.get("away_team"))
                    known_dt = parsed(known.get("kickoff"))
                    if not all((item_home, item_away, known_home, known_away, item_dt, known_dt)):
                        continue
                    home_ratio = SequenceMatcher(None, item_home, known_home).ratio()
                    away_ratio = SequenceMatcher(None, item_away, known_away).ratio()
                    same_paris_day = item_dt.astimezone(paris).date() == known_dt.astimezone(paris).date()
                    close_kickoff = abs((item_dt - known_dt).total_seconds()) <= 3 * 3600
                    if home_ratio >= 0.93 and away_ratio >= 0.93 and same_paris_day and close_kickoff:
                        strict_candidates.append(known)
                if len(strict_candidates) == 1:
                    source_links_to_store.append((str(strict_candidates[0]["id"]), api_fixture_id, "strict_ordered_teams_kickoff_unique"))
                # Ambiguous or loose duplicates stay deduplicated locally but are not cross-linked.
                continue
            item.setdefault("updated_at", now)
            accepted.append(item)
            source_links_to_store.append((str(item["id"]), api_fixture_id, "imported_api_football_fixture"))
            existing_rows.append(item)
            added += 1
        if accepted:
            with connect(path) as conn:
                conn.executemany(
                    """INSERT INTO matches
                       (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
                       VALUES (:id, :competition, :home_team, :away_team, :kickoff, :home_score, :away_score, :data_source, :updated_at)
                       ON CONFLICT(id) DO UPDATE SET
                         competition=excluded.competition,
                         home_team=excluded.home_team,
                         away_team=excluded.away_team,
                         kickoff=excluded.kickoff,
                         home_score=COALESCE(excluded.home_score, matches.home_score),
                         away_score=COALESCE(excluded.away_score, matches.away_score),
                         data_source=excluded.data_source,
                         updated_at=excluded.updated_at""",
                    accepted,
                )
        source_links_accepted = source_links_conflicts = 0
        if source_links_to_store:
            from backend.app.matchiq_cross_source import register_source_link
            for canonical_match_id, external_id, method in source_links_to_store:
                if external_id.isdigit():
                    if register_source_link(
                        path, canonical_match_id, "api_football", external_id,
                        method=method, confidence=1.0,
                    ):
                        source_links_accepted += 1
                    else:
                        source_links_conflicts += 1
        with connect(path) as conn:
            after_competitions = {r[0] for r in conn.execute("SELECT DISTINCT competition FROM matches").fetchall()}
        return {
            "status": result.get("status", "ok"), "source": result.get("source", "API-FOOTBALL"),
            "window_start": result.get("window_start"), "window_end": result.get("window_end"),
            "fixtures_found": len(incoming), "api_football_added": added,
            "api_football_updated": updated, "duplicates_skipped": duplicates,
            "source_links_accepted": source_links_accepted,
            "source_links_conflicts": source_links_conflicts,
            "competitions_with_fixtures": result.get("competitions_with_fixtures", 0),
            "new_competition_labels_in_db": len(after_competitions - before_competitions),
            "days_requested": result.get("days_requested", 0), "days_processed": result.get("days_processed", 0),
            "network_requests_made": result.get("network_requests_made", 0),
            "cache_hits": result.get("cache_hits", 0),
            "daily_quota_remaining": result.get("daily_quota_remaining"),
            "per_minute_quota_remaining": result.get("per_minute_quota_remaining"),
            "raw_fixtures_scanned": result.get("raw_fixtures_scanned", 0),
            "invalid_fixtures_skipped": result.get("invalid_fixtures_skipped", 0),
            "failures": result.get("failures", []), "note": result.get("note", ""),
        }

    @app.post("/api/sources/api-football/results/refresh")
    def refresh_api_football_results(
        days_back: int = Query(default=3, ge=1, le=7),
    ):
        """Récupère manuellement les résultats API-Football récents, sans fusion destructive."""
        from backend.app.api_football_provider import (
            ApiFootballConfigurationError,
            ApiFootballError,
            MAX_NETWORK_REQUESTS_PER_DAY,
            MIN_DAILY_QUOTA_RESERVE,
            _quota_remaining,
            _today_attempt_count,
            fetch_api_football_results,
        )
        from backend.app.recommendation_service import (
            competition_family,
            normalize_team,
            parse_datetime,
            same_historical_match,
        )

        # Fail closed: verify the provider's remaining daily quota before any
        # forced per-day results request. The /status check does not fetch fixtures.
        try:
            quota_remaining = int(_quota_remaining())
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Quota API-Football impossible à vérifier ; aucun résultat demandé.",
            ) from exc

        required_reserve = MIN_DAILY_QUOTA_RESERVE
        if quota_remaining - days_back < required_reserve:
            raise HTTPException(
                status_code=503,
                detail={
                    "message": "Rafraîchissement arrêté pour préserver la réserve API-Football.",
                    "quota_remaining": quota_remaining,
                    "requests_planned": days_back,
                    "reserve_required": required_reserve,
                },
            )

        attempts_today = _today_attempt_count()
        if attempts_today + days_back > MAX_NETWORK_REQUESTS_PER_DAY:
            raise HTTPException(
                status_code=429,
                detail={
                    "message": "Plafond local quotidien API-Football insuffisant pour cette fenêtre.",
                    "attempts_today": attempts_today,
                    "requests_planned": days_back,
                    "daily_local_cap": MAX_NETWORK_REQUESTS_PER_DAY,
                },
            )

        try:
            result = fetch_api_football_results(days_back=days_back)
        except ApiFootballConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ApiFootballError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Échec de récupération des résultats ({type(exc).__name__}).",
            ) from exc

        incoming = result.get("items") or []
        if result.get("status") == "error" and not incoming:
            failures = result.get("failures") or ["Aucun jour n'a pu être récupéré."]
            raise HTTPException(status_code=502, detail=str(failures[0]))

        now_dt = datetime.now(timezone.utc)
        now_stamp = now_dt.isoformat()
        final_statuses = {"FT", "AET", "PEN"}
        valid_records = []
        invalid_records = 0

        for raw in incoming:
            if not isinstance(raw, dict):
                invalid_records += 1
                continue
            status = str(raw.get("fixture_status") or "").upper()
            fixture_id = str(raw.get("id") or "").strip()
            kickoff = parse_datetime(raw.get("kickoff"))
            try:
                home_score = int(raw.get("home_score"))
                away_score = int(raw.get("away_score"))
            except (TypeError, ValueError, OverflowError):
                invalid_records += 1
                continue
            if (
                not fixture_id.startswith("api-football:")
                or status not in final_statuses
                or kickoff is None
                or kickoff > now_dt
                or home_score < 0
                or away_score < 0
                or not raw.get("competition")
                or not raw.get("home_team")
                or not raw.get("away_team")
            ):
                invalid_records += 1
                continue
            valid_records.append({
                "id": fixture_id,
                "competition": str(raw["competition"]),
                "home_team": str(raw["home_team"]),
                "away_team": str(raw["away_team"]),
                "kickoff": kickoff.isoformat(),
                "home_score": home_score,
                "away_score": away_score,
                "fixture_status": status,
                "data_source": "api_football",
                "updated_at": now_stamp,
            })

        def same_event_identity(left, right):
            left_comp = competition_family(left.get("competition"))
            right_comp = competition_family(right.get("competition"))
            if left_comp != right_comp:
                return False
            left_home = normalize_team(left.get("home_team"))
            right_home = normalize_team(right.get("home_team"))
            left_away = normalize_team(left.get("away_team"))
            right_away = normalize_team(right.get("away_team"))
            if not left_home or not left_away or (left_home, left_away) != (right_home, right_away):
                return False
            left_dt = parse_datetime(left.get("kickoff"))
            right_dt = parse_datetime(right.get("kickoff"))
            return bool(left_dt and right_dt and abs((left_dt - right_dt).total_seconds()) <= 36 * 3600)

        historical_inserted = 0
        historical_duplicates = 0
        score_conflicts = 0
        current_matches_updated = 0
        current_matches_corrected = 0
        current_matches_unchanged = 0
        current_matches_other_sources_preserved = 0

        def history_identity(item):
            """Même identité que _match_identity, sans dépendre d'une fonction privée."""
            home = normalize_team(item.get("home_team"))
            away = normalize_team(item.get("away_team"))
            if not home or not away or home == away:
                return None
            return competition_family(item.get("competition")), home, away

        with connect(path) as conn:
            existing_history = [dict(row) for row in conn.execute(
                "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at FROM historical_matches"
            ).fetchall()]
            current_by_id = {
                str(row["id"]): dict(row)
                for row in conn.execute(
                    "SELECT id, home_score, away_score, data_source FROM matches WHERE data_source='api_football'"
                ).fetchall()
            }
            # Ces lignes ne sont jamais modifiées par cette synchronisation.
            current_other_source_ids = {
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM matches WHERE data_source <> 'api_football'"
                ).fetchall()
            }

            # Index construits une fois : l'ancien code reparcourait toute
            # l'historique pour chaque résultat reçu.
            history_by_id = {}
            history_by_identity = {}

            def index_history_row(item):
                item_id = item.get("id")
                if item_id is not None:
                    history_by_id[str(item_id)] = item
                identity = history_identity(item)
                if identity is not None and parse_datetime(item.get("kickoff")) is not None:
                    history_by_identity.setdefault(identity, []).append(item)

            for known in existing_history:
                index_history_row(known)

            for row in valid_records:
                history_id = f"history:{row['id']}"
                history_row = dict(row)
                history_row["id"] = history_id

                same_id_history = history_by_id.get(history_id)
                if same_id_history:
                    old_score = (same_id_history.get("home_score"), same_id_history.get("away_score"))
                    new_score = (row["home_score"], row["away_score"])
                    if old_score != new_score:
                        # Preserve both versions under deterministic IDs; never overwrite the original.
                        score_conflicts += 1
                        conflict_id = f"{history_id}:conflict:{row['home_score']}-{row['away_score']}"
                        conn.execute(
                            """INSERT INTO historical_matches
                               (id, competition, home_team, away_team, kickoff,
                                home_score, away_score, data_source, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                               ON CONFLICT(id) DO NOTHING""",
                            (
                                conflict_id, row["competition"], row["home_team"], row["away_team"],
                                row["kickoff"], row["home_score"], row["away_score"],
                                "api_football", now_stamp,
                            ),
                        )
                        if conn.execute("SELECT changes()").fetchone()[0]:
                            historical_inserted += 1
                            conflict_row = dict(history_row)
                            conflict_row["id"] = conflict_id
                            index_history_row(conflict_row)
                    else:
                        historical_duplicates += 1
                else:
                    candidates = history_by_identity.get(history_identity(history_row), ())
                    identical = next(
                        (known for known in candidates if same_historical_match(history_row, known)),
                        None,
                    )
                    if identical:
                        historical_duplicates += 1
                    else:
                        conflicts = [
                            known for known in candidates
                            if same_event_identity(history_row, known)
                            and (known.get("home_score"), known.get("away_score"))
                                != (row["home_score"], row["away_score"])
                        ]
                        if conflicts:
                            score_conflicts += len(conflicts)
                        conn.execute(
                            """INSERT INTO historical_matches
                               (id, competition, home_team, away_team, kickoff,
                                home_score, away_score, data_source, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                               ON CONFLICT(id) DO NOTHING""",
                            (
                                history_id, row["competition"], row["home_team"], row["away_team"],
                                row["kickoff"], row["home_score"], row["away_score"],
                                "api_football", now_stamp,
                            ),
                        )
                        if conn.execute("SELECT changes()").fetchone()[0]:
                            historical_inserted += 1
                            index_history_row(history_row)

                current = current_by_id.get(row["id"])
                if current:
                    old_home, old_away = current.get("home_score"), current.get("away_score")
                    new_home, new_away = row["home_score"], row["away_score"]
                    if (old_home, old_away) == (new_home, new_away):
                        current_matches_unchanged += 1
                    else:
                        # Le score final FT/AET/PEN du même identifiant API-Football
                        # remplace le score provisoire de cette même source uniquement.
                        # Le WHERE compare aussi l'ancien score pour éviter une écriture
                        # si une autre opération a modifié la ligne entre-temps.
                        cursor = conn.execute(
                            """UPDATE matches SET home_score=?, away_score=?, updated_at=?
                               WHERE id=? AND data_source='api_football'
                               AND home_score IS ? AND away_score IS ?""",
                            (new_home, new_away, now_stamp, row["id"], old_home, old_away),
                        )
                        if cursor.rowcount == 1:
                            current_matches_updated += 1
                            if old_home is not None or old_away is not None:
                                current_matches_corrected += 1
                                conn.execute(
                                    """INSERT INTO match_score_audit (
                                           match_id, competition, home_team, away_team, kickoff,
                                           previous_home_score, previous_away_score,
                                           new_home_score, new_away_score, provider,
                                           fixture_status, changed_at
                                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                    (
                                        row["id"], row["competition"], row["home_team"],
                                        row["away_team"], row["kickoff"],
                                        old_home, old_away, new_home, new_away,
                                        "api_football", row["fixture_status"], now_stamp,
                                    ),
                                )
                            # Mettre à jour l'index mémoire pour rendre la route idempotente
                            # même si le fournisseur renvoie deux fois le même identifiant.
                            current["home_score"] = new_home
                            current["away_score"] = new_away
                            current["updated_at"] = now_stamp
                        else:
                            # Une modification concurrente a empêché l'UPDATE conditionnel.
                            score_conflicts += 1
                elif row["id"] in current_other_source_ids:
                    # Protection explicite : un identifiant déjà détenu par un autre
                    # fournisseur ne doit jamais être corrigé par API-Football.
                    current_matches_other_sources_preserved += 1

        return {
            "status": result.get("status", "ok"),
            "source": result.get("source", "API-FOOTBALL v3 recent final results"),
            "window_start": result.get("window_start"),
            "window_end": result.get("window_end"),
            "days_requested": result.get("days_requested", days_back),
            "days_processed": result.get("days_processed", 0),
            "network_requests_made": result.get("network_requests_made", 0),
            "final_results_received": len(incoming),
            "valid_results": len(valid_records),
            "invalid_records_skipped": invalid_records,
            "historical_inserted": historical_inserted,
            "historical_duplicates_skipped": historical_duplicates,
            "current_matches_updated": current_matches_updated,
            "current_matches_corrected": current_matches_corrected,
            "current_matches_unchanged": current_matches_unchanged,
            "current_matches_other_sources_preserved": current_matches_other_sources_preserved,
            "score_corrections_logged": current_matches_corrected,
            "score_conflicts_preserved": score_conflicts,
            "failures": result.get("failures", []),
            "note": "Récupération manuelle uniquement. Un score final confirmé corrige la ligne matches du même identifiant API-Football ; chaque correction d'un score déjà renseigné est journalisée dans match_score_audit. Les autres fournisseurs et les lignes historiques originales sont préservés.",
        }

    @app.post("/api/sources/openfootball/refresh")
    def refresh_openfootball_source():
        """Importe les calendriers OpenFootball sans clé, sans écraser les autres sources."""
        import re
        import unicodedata
        from difflib import SequenceMatcher
        from zoneinfo import ZoneInfo
        from backend.app.openfootball_provider import fetch_openfootball_fixtures

        paris = ZoneInfo("Europe/Paris")
        result = fetch_openfootball_fixtures(days_ahead=30)
        incoming = [dict(item) for item in result.get("items", [])]
        now = datetime.now(timezone.utc).isoformat()
        added = 0
        duplicates = 0
        updated = 0

        def norm_team(value):
            value = unicodedata.normalize("NFKD", str(value or ""))
            value = "".join(c for c in value if not unicodedata.combining(c))
            tokens = re.sub(r"[^a-z0-9]+", " ", value.lower()).split()
            ignored = {"fc", "cf", "sc", "afc", "ac", "club", "football", "the", "de", "of"}
            return " ".join(token for token in tokens if token not in ignored)

        def parsed(value):
            try:
                dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (TypeError, ValueError):
                return None

        def same_fixture(left, right):
            if str(left.get("id")) == str(right.get("id")):
                return False
            if str(right.get("data_source") or "") == "openfootball":
                return False
            lh, la = norm_team(left.get("home_team")), norm_team(left.get("away_team"))
            rh, ra = norm_team(right.get("home_team")), norm_team(right.get("away_team"))
            if not lh or not la or not rh or not ra:
                return False
            if SequenceMatcher(None, lh, rh).ratio() < 0.88 or SequenceMatcher(None, la, ra).ratio() < 0.88:
                return False
            lt, rt = parsed(left.get("kickoff")), parsed(right.get("kickoff"))
            return bool(lt and rt and abs((lt - rt).total_seconds()) <= 8 * 60 * 60)

        # Read existing rows first; only add unseen fixtures and refresh same-source IDs.
        with connect(path) as conn:
            existing_rows = [dict(row) for row in conn.execute(
                "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at FROM matches"
            ).fetchall()]

        accepted = []
        for item in incoming:
            same_id = next((row for row in existing_rows if str(row.get("id")) == str(item.get("id"))), None)
            if same_id:
                item["updated_at"] = now
                accepted.append(item)
                existing_rows = [item if str(row.get("id")) == str(item.get("id")) else row for row in existing_rows]
                updated += 1
                continue
            if any(same_fixture(item, known) for known in existing_rows):
                duplicates += 1
                continue
            item.setdefault("updated_at", now)
            accepted.append(item)
            existing_rows.append(item)
            added += 1

        if accepted:
            with connect(path) as conn:
                conn.executemany(
                    """INSERT INTO matches
                       (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
                       VALUES (:id, :competition, :home_team, :away_team, :kickoff, :home_score, :away_score, :data_source, :updated_at)
                       ON CONFLICT(id) DO UPDATE SET
                         competition=excluded.competition,
                         home_team=excluded.home_team,
                         away_team=excluded.away_team,
                         kickoff=excluded.kickoff,
                         updated_at=excluded.updated_at""",
                    accepted,
                )

        return {
            "status": "ok" if result.get("files_fetched", 0) else "no_data",
            "source": result.get("source", "OpenFootball"),
            "matches_found": len(incoming),
            "openfootball_added": added,
            "existing_openfootball_updated": updated,
            "duplicates_skipped": duplicates,
            "competitions_with_matches": result.get("competitions_with_matches", 0),
            "catalog_files_found": result.get("catalog_files_found", 0),
            "files_requested": result.get("files_requested", 0),
            "files_fetched": result.get("files_fetched", 0),
            "raw_fixtures_scanned": result.get("raw_fixtures_scanned", 0),
            "fixtures_missing_time_skipped": result.get("fixtures_missing_time_skipped", 0),
            "invalid_fixtures_skipped": result.get("invalid_fixtures_skipped", 0),
            "window_start": result.get("window_start"),
            "window_end": result.get("window_end"),
            "failures": result.get("failures", []),
            "note": result.get("note", ""),
        }

    @app.post("/api/sources/calendar/refresh")
    @app.post("/api/sources/espn/refresh")
    def refresh_espn_source():
        """Aggregate les calendriers ESPN et OpenLigaDB sur 30 jours."""
        import re
        import time
        import unicodedata
        from difflib import SequenceMatcher
        from zoneinfo import ZoneInfo

        paris = ZoneInfo("Europe/Paris")
        today = datetime.now(paris).date()
        last_day = today + timedelta(days=29)

        espn = fetch_espn_fixtures(days_ahead=30)
        all_items = [dict(item) for item in espn.get("items", [])]
        failures = list(espn.get("failures") or [])
        duplicates_skipped = 0
        openliga_added = 0
        openliga_processed = 0
        openliga_catalog_count = 0

        def parse_local(value):
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(
                    str(value).replace("Z", "+00:00")
                )
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(paris)
            except (TypeError, ValueError):
                return None

        def norm_team(value):
            value = unicodedata.normalize("NFKD", str(value or ""))
            value = "".join(c for c in value if not unicodedata.combining(c))
            tokens = re.sub(r"[^a-z0-9]+", " ", value.lower()).split()
            ignored = {
                "fc", "cf", "sc", "afc", "ac", "club", "football",
                "the", "de", "of",
            }
            return " ".join(token for token in tokens if token not in ignored)

        def similar_team(left, right):
            a, b = norm_team(left), norm_team(right)
            if not a or not b:
                return False
            return a == b or SequenceMatcher(None, a, b).ratio() >= 0.84

        def same_fixture(left, right):
            left_source = str(left.get("data_source") or "")
            right_source = str(right.get("data_source") or "")

            if str(left.get("id")) == str(right.get("id")):
                return left_source != right_source
            if left_source == right_source:
                return False

            a = parse_local(left.get("kickoff"))
            b = parse_local(right.get("kickoff"))
            if not a or not b or a.date() != b.date():
                return False
            if abs((a - b).total_seconds()) > 4 * 60 * 60:
                return False

            return (
                similar_team(left.get("home_team"), right.get("home_team"))
                and similar_team(left.get("away_team"), right.get("away_team"))
            )

        # Lire les rencontres déjà stockées, sans modifier la base.
        with connect(path) as conn:
            existing_rows = [
                dict(row) for row in conn.execute(
                    "SELECT id, competition, home_team, away_team, "
                    "kickoff, data_source FROM matches"
                ).fetchall()
            ]

        # Découvrir automatiquement toutes les compétitions publiées par
        # OpenLigaDB pour l'année en cours, sans sélection manuelle de ligues.
        try:
            catalog = fetch_openligadb_available_leagues(today.year)
            unique_catalog = {}
            for league in catalog:
                shortcut = str(league.get("league_shortcut") or "").strip().lower()
                try:
                    season = int(league.get("season") or today.year)
                except (TypeError, ValueError):
                    season = today.year
                if shortcut:
                    unique_catalog[(shortcut, season)] = league

            catalog = list(unique_catalog.items())
            openliga_catalog_count = len(catalog)
        except Exception as exc:
            catalog = []
            failures.append(
                f"OpenLigaDB catalogue : {type(exc).__name__}: {exc}"
            )

        # OpenLigaDB recommande des appels espacés (limite annoncée :
        # 60 requêtes/minute). On attend un peu entre les calendriers.
        for index, ((shortcut, season), league) in enumerate(catalog):
            if index:
                time.sleep(1.05)

            try:
                fixtures = fetch_openligadb_season_matches(shortcut, season)
                openliga_processed += 1

                for fixture in fixtures:
                    row = dict(fixture)
                    if not row.get("id"):
                        continue

                    kickoff = parse_local(row.get("kickoff"))
                    if not kickoff or not (today <= kickoff.date() <= last_day):
                        continue

                    row["data_source"] = "openligadb"
                    row.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
                    row.setdefault("competition", league.get("league_name") or shortcut)
                    row.setdefault("home_score", None)
                    row.setdefault("away_score", None)

                    # Éviter d'afficher deux fois le même match trouvé
                    # chez ESPN et OpenLigaDB.
                    if any(same_fixture(row, known) for known in all_items):
                        duplicates_skipped += 1
                        continue
                    if any(same_fixture(row, known) for known in existing_rows):
                        duplicates_skipped += 1
                        continue

                    all_items.append(row)
                    openliga_added += 1

            except Exception as exc:
                failures.append(
                    f"OpenLigaDB {shortcut}/{season}: "
                    f"{type(exc).__name__}: {exc}"
                )

        # Upsert non destructif : les rencontres déjà en base sont conservées
        # et les données reçues sont actualisées.
        if all_items:
            with connect(path) as conn:
                conn.executemany(
                    """INSERT INTO matches
                       (id, competition, home_team, away_team, kickoff,
                        home_score, away_score, data_source, updated_at)
                       VALUES
                       (:id, :competition, :home_team, :away_team, :kickoff,
                        :home_score, :away_score, :data_source, :updated_at)
                       ON CONFLICT(id) DO UPDATE SET
                         competition=excluded.competition,
                         home_team=excluded.home_team,
                         away_team=excluded.away_team,
                         kickoff=excluded.kickoff,
                         home_score=excluded.home_score,
                         away_score=excluded.away_score,
                         data_source=excluded.data_source,
                         updated_at=excluded.updated_at""",
                    all_items,
                )

        return {
            "status": "ok" if all_items else "no_matches",
            "source": "ESPN + OpenLigaDB",
            "matches_found": len(all_items),
            "openligadb_matches_added": openliga_added,
            "duplicates_skipped": duplicates_skipped,
            "competitions_processed": (
                int(espn.get("competitions_processed", 0))
                + openliga_processed
            ),
            "competitions_requested": (
                int(espn.get("competitions_requested", 0))
                + openliga_catalog_count
            ),
            "window_start": today.isoformat(),
            "window_end": last_day.isoformat(),
            "failures": failures,
            "note": (
                "Calendriers ESPN et OpenLigaDB combinés. "
                "La couverture dépend des rencontres publiées par les sources."
            ),
        }

    @app.post("/api/sources/openligadb/import-history")
    def import_openligadb_history(body: OpenLigaHistoryImportRequest):
        seasons = sorted(set(body.seasons))
        shortcuts = list(dict.fromkeys(
            str(item).strip().lower() for item in body.league_shortcuts
            if str(item).strip()
        ))

        if not shortcuts:
            raise HTTPException(status_code=422, detail="Aucune compétition valide.")
        if any(season < 1990 or season > 2100 for season in seasons):
            raise HTTPException(status_code=422, detail="Une saison doit être comprise entre 1990 et 2100.")

        now = datetime.now(timezone.utc)
        selected: dict[str, dict] = {}
        failures: list[dict[str, object]] = []
        combinations_succeeded = 0
        raw_matches_received = 0
        skipped_without_final_score = 0
        skipped_invalid_or_future = 0

        for shortcut in shortcuts:
            for season in seasons:
                try:
                    fetched = fetch_openligadb_season_matches(shortcut, season)
                    combinations_succeeded += 1
                except (ProviderError, ValueError) as exc:
                    failures.append({
                        "league_shortcut": shortcut,
                        "season": season,
                        "error": str(exc),
                    })
                    continue

                for match in fetched:
                    raw_matches_received += 1

                    if match.get("home_score") is None or match.get("away_score") is None:
                        skipped_without_final_score += 1
                        continue

                    raw_kickoff = str(match.get("kickoff") or "").strip()
                    try:
                        kickoff = datetime.fromisoformat(
                            raw_kickoff.replace("Z", "+00:00")
                        )
                        if kickoff.tzinfo is None:
                            kickoff = kickoff.replace(tzinfo=timezone.utc)
                        kickoff = kickoff.astimezone(timezone.utc)
                    except (TypeError, ValueError):
                        skipped_invalid_or_future += 1
                        continue

                    if kickoff > now:
                        skipped_invalid_or_future += 1
                        continue

                    try:
                        home_score = int(float(match["home_score"]))
                        away_score = int(float(match["away_score"]))
                    except (TypeError, ValueError, OverflowError):
                        skipped_without_final_score += 1
                        continue

                    provider_id = str(match.get("id") or "").strip()
                    if not provider_id:
                        skipped_invalid_or_future += 1
                        continue

                    # L'identifiant intègre compétition et saison afin d'éviter
                    # toute collision entre les imports historiques.
                    history_id = f"history:{shortcut}:{season}:{provider_id}"

                    selected[history_id] = {
                        "id": history_id,
                        "competition": str(match.get("competition") or shortcut),
                        "home_team": str(match.get("home_team") or "Équipe inconnue"),
                        "away_team": str(match.get("away_team") or "Équipe inconnue"),
                        "kickoff": kickoff.isoformat(),
                        "home_score": home_score,
                        "away_score": away_score,
                        "data_source": "openligadb",
                        "updated_at": now.isoformat(),
                    }

        if combinations_succeeded == 0 and failures:
            raise HTTPException(
                status_code=502,
                detail={
                    "message": "Aucune combinaison compétition/saison n'a pu être importée.",
                    "failures": failures,
                },
            )

        records = list(selected.values())
        if records:
            with connect(path) as conn:
                conn.executemany(
                    """
                    INSERT INTO historical_matches (
                        id, competition, home_team, away_team, kickoff,
                        home_score, away_score, data_source, updated_at
                    )
                    VALUES (
                        :id, :competition, :home_team, :away_team, :kickoff,
                        :home_score, :away_score, :data_source, :updated_at
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        competition=excluded.competition,
                        home_team=excluded.home_team,
                        away_team=excluded.away_team,
                        kickoff=excluded.kickoff,
                        home_score=excluded.home_score,
                        away_score=excluded.away_score,
                        data_source=excluded.data_source,
                        updated_at=excluded.updated_at
                    """,
                    records,
                )

        with connect(path) as conn:
            total_history = conn.execute(
                "SELECT COUNT(*) FROM historical_matches"
            ).fetchone()[0]
            date_range = conn.execute(
                "SELECT MIN(kickoff), MAX(kickoff) FROM historical_matches"
            ).fetchone()

        return {
            "status": "ok",
            "source": "OpenLigaDB",
            "requested_combinations": len(shortcuts) * len(seasons),
            "successful_combinations": combinations_succeeded,
            "raw_matches_received": raw_matches_received,
            "matches_upserted": len(records),
            "skipped_without_final_score": skipped_without_final_score,
            "skipped_invalid_or_future": skipped_invalid_or_future,
            "total_historical_matches": total_history,
            "oldest_match": date_range[0],
            "newest_match": date_range[1],
            "failures": failures,
            "note": (
                "Seuls les matchs passés avec deux scores renseignés sont stockés. "
                "L'historique est séparé du calendrier courant. "
                "La couverture dépend des saisons publiées par OpenLigaDB."
            ),
        }


    @app.post("/api/sources/openfootball/import-history")
    def import_openfootball_history(body: OpenFootballHistoryImportRequest):
        from backend.app import openfootball_provider as openfootball

        seasons = list(dict.fromkeys(str(s).strip() for s in body.seasons))
        for season in seasons:
            if not __import__("re").fullmatch(r"(?:19|20|21)\d{2}(?:-\d{2})?", season):
                raise HTTPException(
                    status_code=422,
                    detail=f"Format de saison invalide : {season}",
                )

        competitions = list(dict.fromkeys(
            str(code).strip().lower() for code in body.competitions
        ))
        unsupported = [
            code for code in competitions
            if code not in openfootball.HISTORY_COMPETITIONS
        ]
        if unsupported:
            allowed = ", ".join(sorted(openfootball.HISTORY_COMPETITIONS))
            raise HTTPException(
                status_code=422,
                detail=(
                    "Compétitions non prises en charge : "
                    + ", ".join(unsupported)
                    + f". Codes autorisés : {allowed}."
                ),
            )

        try:
            fetched = openfootball.fetch_openfootball_history(seasons, competitions)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if fetched["successful_files"] == 0:
            raise HTTPException(
                status_code=502,
                detail={
                    "message": "Aucun fichier de résultats OpenFootball n'a pu être récupéré.",
                    "failures": fetched["failures"],
                },
            )

        now = datetime.now(timezone.utc)
        selected: dict[str, dict] = {}
        skipped_future = 0

        for match in fetched["matches"]:
            raw_kickoff = str(match.get("kickoff") or "").strip()
            try:
                kickoff = datetime.fromisoformat(raw_kickoff.replace("Z", "+00:00"))
                if kickoff.tzinfo is None:
                    kickoff = kickoff.replace(tzinfo=timezone.utc)
                kickoff = kickoff.astimezone(timezone.utc)
            except (TypeError, ValueError):
                continue

            if kickoff > now:
                skipped_future += 1
                continue

            try:
                home_score = int(match["home_score"])
                away_score = int(match["away_score"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

            if home_score < 0 or away_score < 0:
                continue

            history_id = str(match.get("id") or "").strip()
            if not history_id:
                continue

            selected[history_id] = {
                "id": history_id,
                "competition": str(match.get("competition") or "OpenFootball"),
                "home_team": str(match.get("home_team") or "").strip(),
                "away_team": str(match.get("away_team") or "").strip(),
                "kickoff": kickoff.isoformat(),
                "home_score": home_score,
                "away_score": away_score,
                "data_source": "openfootball",
                "updated_at": now.isoformat(),
            }

        # Déduplique aussi contre les historiques venant d'autres fournisseurs.
        from backend.app.openfootball_provider import _team_key

        def identity(row):
            return (
                str(row["kickoff"])[:10],
                _team_key(str(row["home_team"])),
                _team_key(str(row["away_team"])),
            )

        inserted_or_updated = []
        skipped_duplicate = 0
        with connect(path) as conn:
            existing = conn.execute("""
                SELECT id, kickoff, home_team, away_team, data_source
                FROM historical_matches
            """).fetchall()
            existing_ids = {str(r["id"]) for r in existing}
            existing_keys = {identity(r) for r in existing}

            for row in selected.values():
                key = identity(row)
                if row["id"] not in existing_ids and key in existing_keys:
                    skipped_duplicate += 1
                    continue
                inserted_or_updated.append(row)
                existing_ids.add(row["id"])
                existing_keys.add(key)

            if inserted_or_updated:
                conn.executemany("""
                    INSERT INTO historical_matches (
                        id, competition, home_team, away_team, kickoff,
                        home_score, away_score, data_source, updated_at
                    )
                    VALUES (
                        :id, :competition, :home_team, :away_team, :kickoff,
                        :home_score, :away_score, :data_source, :updated_at
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        competition=excluded.competition,
                        home_team=excluded.home_team,
                        away_team=excluded.away_team,
                        kickoff=excluded.kickoff,
                        home_score=excluded.home_score,
                        away_score=excluded.away_score,
                        data_source=excluded.data_source,
                        updated_at=excluded.updated_at
                """, inserted_or_updated)

            total_history = conn.execute(
                "SELECT COUNT(*) FROM historical_matches"
            ).fetchone()[0]
            date_range = conn.execute(
                "SELECT MIN(kickoff), MAX(kickoff) FROM historical_matches"
            ).fetchone()

        return {
            "status": "ok",
            "source": "OpenFootball (CC0/public domain)",
            "requested_files": fetched["requested_files"],
            "successful_files": fetched["successful_files"],
            "seasons": seasons,
            "competitions": competitions,
            "raw_matches_received": fetched["raw_matches_received"],
            "matches_upserted": len(inserted_or_updated),
            "skipped_without_final_score": fetched["skipped_without_final_score"],
            "skipped_invalid": fetched["skipped_invalid"],
            "skipped_future": skipped_future,
            "skipped_duplicate": skipped_duplicate,
            "total_historical_matches": total_history,
            "oldest_match": date_range[0],
            "newest_match": date_range[1],
            "failures": fetched["failures"],
            "note": (
                "Les scores sont stockés dans l'historique, jamais dans le calendrier. "
                "La couverture varie selon les fichiers et les saisons publiés."
            ),
        }


    @app.post("/api/sources/openfootball/europe/import-history")
    def import_openfootball_europe_history(
        body: OpenFootballEuropeHistoryImportRequest,
    ):
        import re
        import re
        from datetime import date as date_class
        from backend.app import openfootball_europe_provider as europe
        from backend.app.openfootball_provider import _team_key
        from backend.app.prediction_engine import _competition_family

        seasons = list(dict.fromkeys(str(x).strip() for x in body.seasons))
        countries = list(dict.fromkeys(
            str(x).strip().lower() for x in body.countries
        ))

        try:
            fetched = europe.fetch_openfootball_europe_history(seasons, countries)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Catalogue européen indisponible : {type(exc).__name__}",
            ) from exc

        if fetched["successful_files"] == 0:
            raise HTTPException(
                status_code=502,
                detail={
                    "message": "Aucun fichier historique européen n'a pu être récupéré.",
                    "missing_combinations": fetched.get("missing_combinations", []),
                    "failures": fetched.get("failures", []),
                },
            )

        now = datetime.now(timezone.utc)
        selected: dict[str, dict] = {}
        skipped_future = 0

        for match in fetched["matches"]:
            raw_kickoff = str(match.get("kickoff") or "").strip()
            if not raw_kickoff:
                continue

            # Si seule la date est connue, la conserver sans inventer une heure.
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_kickoff):
                try:
                    date_only = date_class.fromisoformat(raw_kickoff)
                except ValueError:
                    continue
                if date_only > now.date():
                    skipped_future += 1
                    continue
                kickoff_value = raw_kickoff
            else:
                try:
                    kickoff_dt = datetime.fromisoformat(
                        raw_kickoff.replace("Z", "+00:00")
                    )
                    if kickoff_dt.tzinfo is None:
                        kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)
                    kickoff_dt = kickoff_dt.astimezone(timezone.utc)
                except (TypeError, ValueError, OverflowError):
                    continue
                if kickoff_dt > now:
                    skipped_future += 1
                    continue
                kickoff_value = kickoff_dt.isoformat()

            try:
                home_score = int(match["home_score"])
                away_score = int(match["away_score"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

            if home_score < 0 or away_score < 0:
                continue

            history_id = str(match.get("id") or "").strip()
            home = str(match.get("home_team") or "").strip()
            away = str(match.get("away_team") or "").strip()
            competition = str(match.get("competition") or "").strip()
            if not history_id or not home or not away or not competition:
                continue

            selected[history_id] = {
                "id": history_id,
                "competition": competition,
                "home_team": home,
                "away_team": away,
                "kickoff": kickoff_value,
                "home_score": home_score,
                "away_score": away_score,
                "data_source": str(
                    match.get("data_source") or "openfootball-europe"
                ),
                "updated_at": now.isoformat(),
            }

        def identity(row):
            return (
                _competition_family(row.get("competition")),
                str(row.get("kickoff") or "")[:10],
                _team_key(str(row.get("home_team") or "")),
                _team_key(str(row.get("away_team") or "")),
                row.get("home_score"),
                row.get("away_score"),
            )

        inserted_or_updated = []
        skipped_duplicate = 0

        with connect(path) as conn:
            existing = conn.execute("""
                SELECT id, competition, kickoff, home_team, away_team,
                       home_score, away_score
                FROM historical_matches
            """).fetchall()

            existing_ids = {str(row["id"]) for row in existing}
            existing_keys = {identity(dict(row)) for row in existing}

            for row in selected.values():
                key = identity(row)
                if row["id"] not in existing_ids and key in existing_keys:
                    skipped_duplicate += 1
                    continue

                inserted_or_updated.append(row)
                existing_ids.add(row["id"])
                existing_keys.add(key)

            if inserted_or_updated:
                conn.executemany("""
                    INSERT INTO historical_matches (
                        id, competition, home_team, away_team, kickoff,
                        home_score, away_score, data_source, updated_at
                    )
                    VALUES (
                        :id, :competition, :home_team, :away_team, :kickoff,
                        :home_score, :away_score, :data_source, :updated_at
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        competition=excluded.competition,
                        home_team=excluded.home_team,
                        away_team=excluded.away_team,
                        kickoff=excluded.kickoff,
                        home_score=excluded.home_score,
                        away_score=excluded.away_score,
                        data_source=excluded.data_source,
                        updated_at=excluded.updated_at
                """, inserted_or_updated)

            total_history = conn.execute(
                "SELECT COUNT(*) FROM historical_matches"
            ).fetchone()[0]
            date_range = conn.execute(
                "SELECT MIN(kickoff), MAX(kickoff) FROM historical_matches"
            ).fetchone()

        return {
            "status": "ok",
            "source": "OpenFootball Europe (CC0/public domain)",
            "countries": fetched["countries"],
            "seasons": fetched["seasons"],
            "catalog_files_found": fetched["catalog_files_found"],
            "requested_combinations": fetched["requested_combinations"],
            "requested_files": fetched["requested_files"],
            "successful_files": fetched["successful_files"],
            "raw_matches_received": fetched["raw_matches_received"],
            "matches_upserted": len(inserted_or_updated),
            "skipped_without_final_score": fetched["skipped_without_final_score"],
            "skipped_invalid": fetched["skipped_invalid"],
            "skipped_future": skipped_future,
            "skipped_duplicate": skipped_duplicate,
            "skipped_duplicate_in_source": fetched["skipped_duplicate_in_source"],
            "missing_combinations": fetched["missing_combinations"],
            "total_historical_matches": total_history,
            "oldest_match": date_range[0],
            "newest_match": date_range[1],
            "failures": fetched["failures"],
            "note": (
                "Les résultats sont stockés uniquement dans historical_matches. "
                "Les scores finaux manquants sont ignorés, sans être inventés."
            ),
        }

    @app.get("/api/sources/football-data-org/status")
    def football_data_org_status():
        from backend.app.football_data_org_provider import is_configured
        with connect(path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS matchiq_source_sync_status (
                source TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT,
                status TEXT NOT NULL DEFAULT 'never_run', message TEXT,
                rows_received INTEGER NOT NULL DEFAULT 0, rows_added INTEGER NOT NULL DEFAULT 0,
                rows_updated INTEGER NOT NULL DEFAULT 0, rows_skipped INTEGER NOT NULL DEFAULT 0
            )""")
            row = conn.execute("SELECT * FROM matchiq_source_sync_status WHERE source='football-data.org'").fetchone()
        return {
            "source": "football-data.org API v4", "configured": is_configured(),
            "status": dict(row) if row else {"source": "football-data.org", "status": "never_run", "last_attempt": None, "last_success": None},
            "free_plan_note": "Le forfait gratuit couvre 12 compétitions et peut fournir des scores retardés; quotas et droits dépendent du compte.",
            "odds_available_from_this_plan": False,
        }

    def _require_source_admin(request: Request):
        if os.environ.get("MATCHIQ_PUBLIC_MODE") == "1":
            expected = os.environ.get("MATCHIQ_ADMIN_TOKEN", "")
            supplied = request.headers.get("x-matchiq-admin", "")
            if not expected or not secrets.compare_digest(supplied, expected):
                raise HTTPException(status_code=403, detail="Opération réservée à l'administrateur.")

    @app.get("/api/sources/football-data-org/competitions")
    def football_data_org_competitions(request: Request):
        _require_source_admin(request)
        from backend.app.football_data_org_provider import (
            FootballDataOrgConfigurationError, FootballDataOrgError, fetch_competitions,
        )
        try:
            return fetch_competitions()
        except FootballDataOrgConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (FootballDataOrgError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/sources/football-data-org/standings/{competition_code}")
    def football_data_org_standings(competition_code: str, request: Request):
        _require_source_admin(request)
        from backend.app.football_data_org_provider import (
            FootballDataOrgConfigurationError, FootballDataOrgError, fetch_standings,
        )
        try:
            return fetch_standings(competition_code)
        except FootballDataOrgConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (FootballDataOrgError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/sources/football-data-org/refresh")
    def refresh_football_data_org_source(days_ahead: int = Query(default=30, ge=1, le=30)):
        from datetime import date
        from backend.app.football_data_org_provider import (
            FootballDataOrgConfigurationError, FootballDataOrgError, fetch_matches,
        )
        from backend.app.recommendation_service import same_fixture
        today = datetime.now(timezone.utc).date()
        window_start = today - timedelta(days=14)
        last_day = today + timedelta(days=days_ahead)
        stamp = datetime.now(timezone.utc).isoformat()
        with connect(path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS matchiq_source_sync_status (
                source TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT,
                status TEXT NOT NULL DEFAULT 'never_run', message TEXT,
                rows_received INTEGER NOT NULL DEFAULT 0, rows_added INTEGER NOT NULL DEFAULT 0,
                rows_updated INTEGER NOT NULL DEFAULT 0, rows_skipped INTEGER NOT NULL DEFAULT 0
            )""")
            conn.execute("""INSERT INTO matchiq_source_sync_status(source,last_attempt,status,message)
                VALUES('football-data.org',?,'running',NULL)
                ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt,status='running',message=NULL""", (stamp,))
        try:
            result = fetch_matches(window_start, last_day)
        except FootballDataOrgConfigurationError as exc:
            with connect(path) as conn:
                conn.execute("UPDATE matchiq_source_sync_status SET status='configuration_error',message=? WHERE source='football-data.org'", (str(exc)[:500],))
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (FootballDataOrgError, ValueError) as exc:
            with connect(path) as conn:
                conn.execute("UPDATE matchiq_source_sync_status SET status='error',message=? WHERE source='football-data.org'", (str(exc)[:500],))
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        incoming = result.get("matches") or []
        from backend.app.recommendation_service import same_fixture, same_historical_match, parse_datetime
        with connect(path) as conn:
            existing_rows = [dict(r) for r in conn.execute("""SELECT id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at FROM matches""").fetchall()]
            existing_history = [dict(r) for r in conn.execute("""SELECT id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at FROM historical_matches""").fetchall()]
        added = updated = skipped = history_added = history_duplicates = past_unscored = 0
        to_save = []
        history_save = []
        now_stamp = datetime.now(timezone.utc).isoformat()
        for item in incoming:
            row = {key: item.get(key) for key in ("id", "competition", "home_team", "away_team", "kickoff", "home_score", "away_score", "data_source")}
            row["updated_at"] = now_stamp
            dt = parse_datetime(row.get("kickoff"))
            if row.get("home_score") is not None and row.get("away_score") is not None:
                history_row = dict(row)
                history_row["id"] = "history:" + str(row["id"])
                if any(str(r.get("id")) == history_row["id"] for r in existing_history):
                    history_save.append(history_row)
                    continue
                if any(same_historical_match(history_row, known) for known in existing_history):
                    history_duplicates += 1
                    continue
                history_save.append(history_row); existing_history.append(history_row); history_added += 1
                continue
            if dt is None or dt < datetime.now(timezone.utc):
                past_unscored += 1
                continue
            existing_id = next((r for r in existing_rows if str(r.get("id")) == str(row["id"])), None)
            if existing_id:
                to_save.append(row); updated += 1
                existing_rows = [row if str(r.get("id")) == str(row.get("id")) else r for r in existing_rows]
                continue
            if any(same_fixture(row, known) for known in existing_rows):
                skipped += 1
                continue
            to_save.append(row); existing_rows.append(row); added += 1
        if to_save:
            with connect(path) as conn:
                conn.executemany("""INSERT INTO matches(id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at)
                    VALUES(:id,:competition,:home_team,:away_team,:kickoff,:home_score,:away_score,:data_source,:updated_at)
                    ON CONFLICT(id) DO UPDATE SET competition=excluded.competition,home_team=excluded.home_team,away_team=excluded.away_team,
                    kickoff=excluded.kickoff,home_score=COALESCE(excluded.home_score,matches.home_score),
                    away_score=COALESCE(excluded.away_score,matches.away_score),data_source=excluded.data_source,updated_at=excluded.updated_at""", to_save)
        if history_save:
            with connect(path) as conn:
                conn.executemany("""INSERT INTO historical_matches(id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at)
                    VALUES(:id,:competition,:home_team,:away_team,:kickoff,:home_score,:away_score,:data_source,:updated_at)
                    ON CONFLICT(id) DO UPDATE SET competition=excluded.competition,home_team=excluded.home_team,away_team=excluded.away_team,
                    kickoff=excluded.kickoff,home_score=excluded.home_score,away_score=excluded.away_score,data_source=excluded.data_source,updated_at=excluded.updated_at""", history_save)
        finished = datetime.now(timezone.utc).isoformat()
        with connect(path) as conn:
            conn.execute("""UPDATE matchiq_source_sync_status SET last_success=?,status='ok',message=?,rows_received=?,rows_added=?,rows_updated=?,rows_skipped=? WHERE source='football-data.org'""",
                (finished, f"fenêtre {window_start.isoformat()} à {last_day.isoformat()}", len(incoming), added + history_added, updated, skipped + history_duplicates + past_unscored + int(result.get("invalid_matches_skipped") or 0)))
        return {
            "status":"ok", "source":result.get("source"), "window_start":result.get("window_start"), "window_end":result.get("window_end"),
            "raw_matches_received":result.get("raw_matches_received",0), "matches_added":added, "matches_updated":updated,
            "historical_results_added":history_added, "historical_duplicates_skipped":history_duplicates,
            "past_unscored_skipped":past_unscored, "duplicates_skipped":skipped, "invalid_matches_skipped":result.get("invalid_matches_skipped",0),
            "competitions_with_fixtures":len(result.get("competitions") or []), "competitions":result.get("competitions") or [],
            "note":result.get("note"),
        }

    @app.post("/api/sources/api-football/odds/refresh")
    def refresh_api_football_odds(days_ahead: int = Query(default=7, ge=1, le=14), max_calls: int = Query(default=8, ge=1, le=10)):
        import json
        import re
        from backend.app import api_football_provider as fixture_provider
        from backend.app.api_football_odds_provider import ApiFootballOddsError, fetch_odds_for_fixture
        from backend.app.recommendation_service import parse_datetime, is_european_odds_competition, is_senior_competition, odds_competition_priority, same_fixture, sort_odds_refresh_candidates
        now = datetime.now(timezone.utc)
        last_day = now + timedelta(days=days_ahead)
        reserve = 15
        try:
            key = fixture_provider._api_key()
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Clé API-Football absente ou illisible.") from exc
        quota_fn = getattr(fixture_provider, "_quota_remaining", None)
        remaining = None
        if callable(quota_fn):
            try:
                remaining = int(quota_fn(key))
            except Exception:
                # Do not spend odds calls if the live quota cannot be checked reliably.
                raise HTTPException(status_code=503, detail="Impossible de vérifier le quota API-Football; aucune cote demandée.")
        if remaining is not None and remaining <= reserve:
            return {"status":"quota_reserve", "requests_made":0, "quota_remaining":remaining, "reserve_required":reserve, "message":"Aucun appel de cotes lancé afin de préserver le quota API-Football."}
        with connect(path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS matchiq_odds_cache (
                fixture_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, odds_json TEXT NOT NULL,
                captured_at TEXT NOT NULL, raw_events INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ok'
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS matchiq_odds_daily_budget (
                utc_day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0
            )""")
            candidates = [dict(r) for r in conn.execute("""SELECT id,competition,home_team,away_team,kickoff,data_source FROM matches
                WHERE id LIKE 'api-football:%' AND home_score IS NULL AND away_score IS NULL ORDER BY kickoff""").fetchall()]
            canonical_rows = [dict(r) for r in conn.execute("""SELECT id,competition,home_team,away_team,kickoff,data_source FROM matches
                WHERE id NOT LIKE 'api-football:%'""").fetchall()]
            cache_rows = {r["fixture_id"]: dict(r) for r in conn.execute("SELECT * FROM matchiq_odds_cache").fetchall()}
            today = now.date().isoformat()
            budget_row = conn.execute("SELECT calls FROM matchiq_odds_daily_budget WHERE utc_day=?", (today,)).fetchone()
            calls_today = int(budget_row[0]) if budget_row else 0
        candidates = [
            r for r in candidates
            if (dt := parse_datetime(r.get("kickoff"))) is not None
            and now <= dt <= last_day
            and is_european_odds_competition(r.get("competition"))
            and is_senior_competition(r.get("competition"))
        ]
        # Use the same competition priority as local odds-analysis views; this
        # keeps the capped free API quota focused on the most useful fixtures.
        candidates = sort_odds_refresh_candidates(candidates)
        requests_made = cache_hits = odds_found = empty_odds = 0
        errors = []
        for match in candidates:
            fixture_id = str(match["id"]).split(":", 1)[1]
            existing = cache_rows.get(fixture_id)
            if existing:
                try:
                    fresh = (now - (parse_datetime(existing["captured_at"]) or datetime.min.replace(tzinfo=timezone.utc))) < timedelta(hours=6)
                except Exception:
                    fresh = False
                if fresh:
                    cache_hits += 1
                    continue
            if calls_today >= 10 or requests_made >= max_calls:
                break
            if remaining is not None and remaining - requests_made <= reserve:
                break
            try:
                fetched = fetch_odds_for_fixture(fixture_id, match["home_team"], match["away_team"])
            except Exception as exc:
                errors.append({"fixture_id": fixture_id, "error": str(exc)[:250]})
                if "429" in str(exc) or "quota" in str(exc).lower():
                    break
                # Do not repeat an inaccessible fixture on every request.
                fetched = {"odds": {}, "captured_at": datetime.now(timezone.utc).isoformat(), "raw_events": 0}
            captured = fetched.get("captured_at") or datetime.now(timezone.utc).isoformat()
            odds = fetched.get("odds") or {}
            # Preserve the provider fixture ID for refreshes, but link the cache to
            # an already-present canonical match when teams and kickoff agree.
            cache_match_id = match["id"]
            compare_match = dict(match)
            compare_match["data_source"] = "api_football"
            counterpart = next((known for known in canonical_rows if same_fixture(compare_match, known)), None)
            if counterpart:
                cache_match_id = counterpart["id"]
            with connect(path) as conn:
                conn.execute("""INSERT INTO matchiq_odds_cache(fixture_id,match_id,odds_json,captured_at,raw_events,status)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(fixture_id) DO UPDATE SET match_id=excluded.match_id,odds_json=excluded.odds_json,
                    captured_at=excluded.captured_at,raw_events=excluded.raw_events,status=excluded.status""",
                    (fixture_id, cache_match_id, json.dumps(odds, ensure_ascii=False), captured, int(fetched.get("raw_events") or 0), "ok" if odds else "no_odds"))
                conn.execute("""INSERT INTO matchiq_odds_daily_budget(utc_day,calls) VALUES(?,1)
                    ON CONFLICT(utc_day) DO UPDATE SET calls=calls+1""", (today,))
            requests_made += 1; calls_today += 1
            if odds: odds_found += 1
            else: empty_odds += 1
        return {"status":"ok", "source":"API-Football odds endpoint", "requests_made":requests_made,
            "cache_hits":cache_hits, "fixtures_with_odds":odds_found, "fixtures_without_odds":empty_odds,
            "daily_local_odds_calls":calls_today, "daily_odds_call_cap":10, "quota_remaining_before":remaining,
            "quota_reserve":reserve, "errors":errors,
            "note":"La recherche est limitée à 10 appels de cotes/jour et conserve une réserve de 15 appels fournisseur lorsque le quota peut être lu. Les cotes sont mises en cache 6 h."}

    # StrikerAPI : accès explicite aux données avec cache SQLite.
    # Les requêtes externes ne sont faites que par le POST query.
    def _mi_striker_cache_ensure():
        with connect(path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS matchiq_strikerapi_cache (
                    cache_key TEXT PRIMARY KEY,
                    tool TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    credits_used INTEGER,
                    credits_remaining INTEGER
                )
            """)

    def _mi_striker_cache_key(tool, params):
        import json
        return tool + ":" + json.dumps(
            params, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )

    def _mi_striker_cache_get(tool, params, ttl_seconds=None):
        import json
        from datetime import datetime, timezone

        _mi_striker_cache_ensure()
        key = _mi_striker_cache_key(tool, params)

        with connect(path) as conn:
            row = conn.execute("""
                SELECT payload_json, captured_at, credits_used, credits_remaining
                FROM matchiq_strikerapi_cache WHERE cache_key=?
            """, (key,)).fetchone()

        if not row:
            return None

        captured = row["captured_at"]
        try:
            parsed = datetime.fromisoformat(str(captured).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - parsed).total_seconds()
        except (TypeError, ValueError):
            age = float("inf")

        if ttl_seconds is not None and age > ttl_seconds:
            return None

        return (
            json.loads(row["payload_json"]),
            {
                "credits_used": row["credits_used"],
                "credits_remaining": row["credits_remaining"],
            },
            captured,
        )

    def _mi_striker_cache_put(tool, params, payload, metadata):
        import json
        from datetime import datetime, timezone

        _mi_striker_cache_ensure()
        key = _mi_striker_cache_key(tool, params)
        captured = datetime.now(timezone.utc).isoformat()

        with connect(path) as conn:
            conn.execute("""
                INSERT INTO matchiq_strikerapi_cache
                    (cache_key, tool, params_json, payload_json, captured_at,
                     credits_used, credits_remaining)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    captured_at=excluded.captured_at,
                    credits_used=excluded.credits_used,
                    credits_remaining=excluded.credits_remaining
            """, (
                key,
                tool,
                json.dumps(params, sort_keys=True, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False),
                captured,
                metadata.get("credits_used"),
                metadata.get("credits_remaining"),
            ))
        return captured

    def _mi_striker_ttl_seconds(tool):
        return {
            "list_teams": 7 * 86400,
            "search_players": 7 * 86400,
            "get_schedule": 3600,
            "list_games": 30 * 60,
            "get_odds": 3600,
            "get_player_props": 3600,
            "get_line_movement": 3600,
            "get_lineups": 3600,
            "get_player": 86400,
            "get_player_games": 86400,
            "get_game": 86400,
            "get_team_stats": 86400,
            "get_leaders": 86400,
            "get_standings": 6 * 3600,
            "get_ratings": 86400,
            "get_head_to_head": 86400,
            "get_events": 86400,
            "get_shot_map": 86400,
            "get_prop_history": 86400,
        }.get(tool, 6 * 3600)

    def _mi_striker_call_cached(
        tool, params, force=False, allow_expensive=False,
        confirm_spend=False,
    ):
        from fastapi import HTTPException
        from backend.app import strikerapi_provider, strikerapi_budget

        if force and not confirm_spend:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Le contournement du cache exige "
                    "confirm_spend=true. Il peut consommer des crédits."
                ),
            )

        ttl = _mi_striker_ttl_seconds(tool)

        if not force:
            cached = _mi_striker_cache_get(tool, params, ttl)
            if cached:
                payload, metadata, captured = cached
                return payload, metadata, True, captured

        try:
            cost = strikerapi_provider.estimated_credits(tool, params)
        except strikerapi_provider.StrikerAPIError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if cost > 5 and not allow_expensive:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{tool} est estimé à {cost} crédits. "
                    "Confirme explicitement avec allow_expensive=true "
                    "après avoir consulté le budget."
                ),
            )

        try:
            reservation_id, _ = strikerapi_budget.reserve(
                path,
                tool=tool,
                cache_key=_mi_striker_cache_key(tool, params),
                estimated_credits=cost,
                allow_retry=bool(force and confirm_spend),
            )
        except strikerapi_budget.StrikerBudgetExceeded as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

        try:
            payload, metadata = strikerapi_provider.call_tool(tool, params)
        except strikerapi_provider.StrikerAPIError as exc:
            # Conserver les en-têtes de crédit d'une réponse HTTP en erreur.
            # Si le fournisseur ne les a pas fournis, le budget garde
            # l'estimation prudente habituelle.
            error_metadata = getattr(exc, "metadata", {})
            if not isinstance(error_metadata, dict):
                error_metadata = {}
            error_metadata = {**error_metadata, "error_message": str(exc)[:300]}
            strikerapi_budget.finish(
                path,
                reservation_id,
                success=False,
                estimated_credits=cost,
                metadata=error_metadata,
            )

            # Secours local : une ancienne réponse peut rester utile.
            stale = _mi_striker_cache_get(tool, params, None)
            if stale:
                stale_payload, stale_metadata, stale_captured = stale
                return (
                    stale_payload,
                    {
                        **stale_metadata,
                        "stale_fallback": True,
                        "refresh_error": str(exc)[:200],
                    },
                    True,
                    stale_captured,
                )

            provider_http_status = error_metadata.get("http_status")
            try:
                provider_http_status = int(provider_http_status)
            except (TypeError, ValueError, OverflowError):
                provider_http_status = None
            outward_status = (
                provider_http_status
                if provider_http_status is not None and 400 <= provider_http_status <= 599
                else 502
            )
            raise HTTPException(status_code=outward_status, detail=str(exc)) from exc

        strikerapi_budget.finish(
            path,
            reservation_id,
            success=True,
            estimated_credits=cost,
            metadata=metadata,
        )
        captured = _mi_striker_cache_put(tool, params, payload, metadata)
        return payload, metadata, False, captured


    def _mi_striker_auto_enrich(match: dict, depth: str = "expert") -> dict:
        """Enrichit le match demandé avec cache, budget et identité vérifiée."""
        from backend.app import strikerapi_provider
        from backend.app.strikerapi_automation import (
            AUTOMATIC_ENRICHMENT_ENABLED,
            automatic_enrich_match,
        )
        from backend.app.strikerapi_identity import (
            find_registered_game_id,
            register_verified_game_id,
        )

        if not AUTOMATIC_ENRICHMENT_ENABLED:
            return {
                "source": "StrikerAPI",
                "automatic": False,
                "external_calls": [],
                "game_id": None,
                "status": "automatic_disabled",
                "message": "Enrichissement automatique désactivé ; aucun appel externe.",
            }

        configured = strikerapi_provider.is_configured()
        maximum_depth = str(depth or "expert").strip().casefold() in {
            "maximum", "max"
        }

        def call_cached(tool, params):
            # Ne contourne jamais le cache, le budget ou l'anti-répétition.
            # Aucun force/confirm_spend automatique.
            return _mi_striker_call_cached(tool, params)

        def lookup_game_id(selected_match, source_scope):
            return find_registered_game_id(
                path,
                selected_match,
                source_scope=source_scope,
            )

        def register_game_id(selected_match, source_game, source_scope):
            return register_verified_game_id(
                path,
                selected_match,
                source_game,
                source_scope=source_scope,
            )

        return automatic_enrich_match(
            match,
            call_cached,
            configured=configured,
            include_team_stats=maximum_depth,
            lookup_game_id=lookup_game_id,
            register_game_id=register_game_id,
        )


    @app.get("/api/sources/kickoffapi/status")
    def kickoffapi_status():
        from backend.app import kickoffapi_provider
        return {
            "source": "KickoffAPI v2", "configured": kickoffapi_provider.is_configured(),
            "report_enrichment_enabled": True,
            "priority": 1,
            "daily_free_plan_documented": 100,
            "minute_free_plan_documented": 30,
            "local_budget": kickoffapi_provider.local_usage_status(),
            "message": "Statut et compteur locaux uniquement : aucune requête réseau pour afficher cette route."
                if kickoffapi_provider.is_configured() else "Configure KICKOFF_API_KEY pour activer la source."
        }

    @app.post("/api/sources/kickoffapi/account")
    def kickoffapi_account_status():
        from backend.app import kickoffapi_provider
        if not kickoffapi_provider.is_configured():
            raise HTTPException(status_code=503, detail="Clé KickoffAPI absente.")
        try:
            data, metadata = kickoffapi_provider.account_status()
        except kickoffapi_provider.KickoffAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "ok", "account": data, "headers": metadata, "note": "Cette vérification consomme une requête API KickoffAPI."}

    @app.get("/api/sources/strikerapi/budget")
    def strikerapi_budget_status():
        from backend.app import strikerapi_budget

        return {
            "status": "ok",
            "source": "StrikerAPI",
            "budget": strikerapi_budget.snapshot(path),
            "note": (
                "Solde fournisseur mémorisé depuis le dernier en-tête reçu. "
                "Les appels effectués hors de MatchIQ peuvent rendre "
                "ce solde moins récent."
            ),
        }

    @app.post("/api/sources/strikerapi/plan")
    def strikerapi_plan(body: dict):
        from backend.app import strikerapi_provider, strikerapi_budget

        requests_to_plan = body.get("requests")
        if (
            not isinstance(requests_to_plan, list)
            or not requests_to_plan
            or len(requests_to_plan) > 20
        ):
            raise HTTPException(
                status_code=400,
                detail="Fournis de 1 à 20 éléments dans requests.",
            )

        planned = []
        unique_misses = set()
        total = 0

        for index, item in enumerate(requests_to_plan, start=1):
            if not isinstance(item, dict):
                raise HTTPException(
                    status_code=400,
                    detail=f"Élément {index} invalide.",
                )

            tool = item.get("tool")
            params = item.get("params", {})

            if tool not in strikerapi_provider.ALLOWED_TOOLS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Endpoint non autorisé à l'élément {index}.",
                )

            if not isinstance(params, dict):
                raise HTTPException(
                    status_code=400,
                    detail=f"params doit être un objet à l'élément {index}.",
                )

            try:
                estimate = strikerapi_provider.estimated_credits(tool, params)
            except strikerapi_provider.StrikerAPIError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            cache_key = _mi_striker_cache_key(tool, params)
            cached = _mi_striker_cache_get(
                tool, params, _mi_striker_ttl_seconds(tool)
            )

            if cached:
                reason = "cache_frais"
                cost = 0
            elif cache_key in unique_misses:
                reason = "doublon_dans_le_plan"
                cost = 0
            else:
                retry = strikerapi_budget.retry_block(
                    path, tool=tool, cache_key=cache_key
                )
                if retry:
                    reason = "anti_repetition_cooldown"
                    cost = 0
                else:
                    reason = "appel_externe_estimé"
                    cost = estimate
                    unique_misses.add(cache_key)

            total += cost
            planned.append({
                "index": index,
                "tool": tool,
                "params": params,
                "reason": reason,
                "estimated_cost_if_executed": cost,
                "requires_allow_expensive": cost > 5,
            })

        budget = strikerapi_budget.snapshot(path)
        planned_cost_allowed = total <= budget["spendable_now"]

        return {
            "status": "plan_only",
            "external_calls_made": 0,
            "credits_spent": 0,
            "estimated_total_cost": total,
            "budget_allows_plan": planned_cost_allowed,
            "budget": budget,
            "items": planned,
            "recommended_pattern": (
                "get_schedule pour la journée ; get_game seulement pour "
                "les matchs sélectionnés ; get_leaders pour un classement "
                "de joueurs. Évite get_player pour chaque joueur si "
                "un endpoint agrégé suffit."
            ),
        }

    @app.get("/api/sources/strikerapi/status")
    def strikerapi_status():
        from datetime import datetime, timezone
        from backend.app import strikerapi_provider
        from backend.app.strikerapi_automation import AUTOMATIC_ENRICHMENT_ENABLED

        _mi_striker_cache_ensure()
        with connect(path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM matchiq_strikerapi_cache"
            ).fetchone()[0]
            latest = conn.execute("""
                SELECT captured_at, credits_remaining
                FROM matchiq_strikerapi_cache
                ORDER BY captured_at DESC LIMIT 1
            """).fetchone()

        last_success = latest["captured_at"] if latest else None
        configured = strikerapi_provider.is_configured()
        connected = False
        if last_success:
            try:
                stamp = datetime.fromisoformat(
                    str(last_success).replace("Z", "+00:00")
                )
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                connected = (
                    datetime.now(timezone.utc) - stamp
                ).total_seconds() <= 86400
            except (TypeError, ValueError):
                connected = False

        return {
            "source": "StrikerAPI",
            "configured": configured,
            "connected": connected,
            "status": (
                "ready" if connected
                else "stale_cache" if last_success
                else "configured_not_yet_tested_by_matchiq" if configured
                else "not_configured"
            ),
            "cached_entries": count,
            "last_success_at": last_success,
            "credits_remaining_last_response": (
                latest["credits_remaining"] if latest else None
            ),
            "automatic_calls": bool(configured and AUTOMATIC_ENRICHMENT_ENABLED),
            "automatic_enrichment_enabled": bool(AUTOMATIC_ENRICHMENT_ENABLED),
            "automatic_mode": "on_report_match_analysis_and_chat_request",
            "note": (
                "Les rapports, analyses de match et discussions qui construisent un rapport "
                "peuvent déclencher un enrichissement pour un match éligible. "
                "Le cache, le budget local, la réserve et l'anti-répétition restent obligatoires. "
                "L'endpoint manuel reste disponible séparément."
            ),
        }

    @app.post("/api/sources/strikerapi/query/{tool}")
    def strikerapi_query(
        tool: str,
        params: dict,
        force: bool = Query(default=False),
        allow_expensive: bool = Query(default=False),
        confirm_spend: bool = Query(default=False),
    ):
        from backend.app import strikerapi_provider

        if tool not in strikerapi_provider.ALLOWED_TOOLS:
            raise HTTPException(
                status_code=404, detail="Endpoint StrikerAPI non autorisé."
            )

        payload, metadata, cached, captured = _mi_striker_call_cached(
            tool, params,
            force=force,
            allow_expensive=allow_expensive,
            confirm_spend=confirm_spend,
        )

        return {
            "status": "ok",
            "source": "StrikerAPI",
            "tool": tool,
            "cached": cached,
            "captured_at": captured,
            "credits_used": metadata.get("credits_used"),
            "credits_remaining": metadata.get("credits_remaining"),
            "data": payload,
        }

    @app.get("/api/sources/strikerapi/cache/{tool}")
    def strikerapi_cached_data(tool: str, params_json: str = Query(default="{}")):
        import json
        from backend.app import strikerapi_provider

        if tool not in strikerapi_provider.ALLOWED_TOOLS:
            raise HTTPException(
                status_code=404, detail="Endpoint StrikerAPI non autorisé."
            )

        try:
            params = json.loads(params_json)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="params_json invalide."
            ) from exc

        if not isinstance(params, dict):
            raise HTTPException(
                status_code=400, detail="params_json doit être un objet JSON."
            )

        result = _mi_striker_cache_get(tool, params)
        if not result:
            raise HTTPException(
                status_code=404, detail="Aucune donnée en cache pour ces paramètres."
            )

        payload, metadata, captured = result
        return {
            "status": "ok",
            "source": "StrikerAPI",
            "tool": tool,
            "cached": True,
            "captured_at": captured,
            "credits_used": metadata.get("credits_used"),
            "credits_remaining": metadata.get("credits_remaining"),
            "data": payload,
        }


    @app.get("/api/analysis/match/{match_id}")
    def api_match_analysis(match_id: str):
        """Rapport détaillé d'un match depuis les données locales."""
        from backend.app.match_analysis_service import build_match_analysis
        from backend.app.recommendation_service import parse_datetime

        with connect(path) as conn:
            match_row = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
            if not match_row:
                raise HTTPException(status_code=404, detail="Match introuvable dans le calendrier local.")
            match = dict(match_row)
            history = [dict(r) for r in conn.execute(
                "SELECT * FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL ORDER BY kickoff DESC"
            ).fetchall()]
            fixture_id = str(match_id).split(":", 1)[-1]
            odds_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_odds_cache'"
            ).fetchone()
            odds_row = (
                conn.execute(
                    "SELECT * FROM matchiq_odds_cache WHERE match_id=? OR fixture_id=? ORDER BY captured_at DESC LIMIT 1",
                    (match_id, fixture_id),
                ).fetchone()
                if odds_table else None
            )
        report = build_match_analysis(match, history, dict(odds_row) if odds_row else None)
        try:
            from backend.app.betting_simulation import get_manual_odds_for_match
            report["manual_winamax_odds"] = get_manual_odds_for_match(path, str(match.get("id") or match_id))
        except Exception:
            report["manual_winamax_odds"] = []
        report["strikerapi_automation"] = _mi_striker_auto_enrich(match, "expert")
        try:
            from backend.app.matchiq_cross_source import enrich_match_data, format_context_for_report
            report["lineup_availability"] = enrich_match_data(match, path, depth="expert")
            old_team_limit = "Les statistiques individuelles, compositions, blessures et suspensions vérifiées ne sont pas connectées."
            if isinstance(report.get("limitations"), list):
                report["limitations"] = [x for x in report["limitations"] if x != old_team_limit]
                report["limitations"].append("La disponibilité des compositions et absences dépend de la couverture, de l'actualité et des identifiants effectivement reliés ; consulter le détail des sources ci-dessous.")
            if isinstance(report.get("report_text"), str):
                report["report_text"] += "\n\n" + format_context_for_report(report["lineup_availability"])
        except Exception as exc:
            report["lineup_availability"] = {"status": "error", "message": f"Fusion gratuite indisponible : {type(exc).__name__}."}
        from backend.app.strikerapi_analysis import (
            enrich_report_with_cached_odds,
            enrich_report_with_cached_bookmaker_odds,
            enrich_report_with_cached_team_stats,
            enrich_report_with_cached_game_stats,
        )
        report = enrich_report_with_cached_odds(report, match, path)
        report = enrich_report_with_cached_bookmaker_odds(report, match, path)
        report = enrich_report_with_cached_team_stats(report, match, path)
        report = enrich_report_with_cached_game_stats(report, match, path)
        return report

    @app.get("/api/analysis/matches")
    def api_match_analyses(days_ahead: int = Query(default=7, ge=1, le=45), limit: int = Query(default=10, ge=1, le=10)):
        """Rapports des prochaines rencontres européennes prioritaires, sans appels externes."""
        from datetime import timedelta
        from backend.app.match_analysis_service import build_match_analysis
        from backend.app.recommendation_service import (
            parse_datetime, is_european_odds_competition, is_senior_competition,
            odds_competition_priority, dedupe_upcoming_matches,
        )
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=days_ahead)
        with connect(path) as conn:
            fixtures = [dict(r) for r in conn.execute(
                "SELECT * FROM matches WHERE home_score IS NULL AND away_score IS NULL"
            ).fetchall()]
            history = [dict(r) for r in conn.execute(
                "SELECT * FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL ORDER BY kickoff DESC"
            ).fetchall()]
            odds_rows = [dict(r) for r in conn.execute("SELECT * FROM matchiq_odds_cache").fetchall()]
        odds_by_match = {str(r.get("match_id")): r for r in odds_rows}
        odds_by_fixture = {str(r.get("fixture_id")): r for r in odds_rows}
        eligible = []
        for fixture in fixtures:
            kickoff = parse_datetime(fixture.get("kickoff"))
            competition = fixture.get("competition")
            if (kickoff is not None and now <= kickoff <= end
                    and is_european_odds_competition(competition)
                    and is_senior_competition(competition)):
                eligible.append(fixture)

        raw_eligible_count = len(eligible)

        # Dédupliquer les fournisseurs avant le tri et la limite d'affichage.
        unique_eligible, duplicate_fixtures_removed = dedupe_upcoming_matches(
            eligible
        )
        unique_eligible.sort(
            key=lambda fixture: (
                odds_competition_priority(fixture.get("competition")),
                parse_datetime(fixture.get("kickoff")) or end,
            )
        )

        reports = []
        for fixture in unique_eligible[:limit]:
            fid = str(fixture.get("id", "")).split(":", 1)[-1]
            cached = odds_by_match.get(str(fixture.get("id"))) or odds_by_fixture.get(fid)
            reports.append(build_match_analysis(fixture, history, cached, now=now))

        return {
            "status": "ok",
            "generated_at": now.isoformat(),
            "days_ahead": days_ahead,
            "raw_matches_eligible": raw_eligible_count,
            "matches_eligible": len(unique_eligible),
            "duplicate_fixtures_removed": duplicate_fixtures_removed,
            "reports_returned": len(reports),
            "reports": reports,
            "note": (
                "Les rencontres sont dédupliquées entre fournisseurs avant "
                "la limite d'affichage. Ces rapports ne déclenchent aucun appel "
                "fournisseur. Pour les paris potentiels, utilise aussi "
                "/api/recommendations/bets ; aucun pari n'est garanti."
            ),
        }

    @app.get("/api/recommendations/bets")
    def recommended_bets(days_ahead: int = Query(default=14, ge=1, le=45), limit: int = Query(default=10, ge=1, le=10), region: str = Query(default="Europe"), competition: Optional[str] = Query(default=None), include_non_senior: bool = Query(default=False), refresh: bool = Query(default=False), depth: str = Query(default="full", pattern="^(full|fast)$"), prediction_scope: int = Query(default=30, ge=0, le=200)):
        import json
        from backend.app.prediction_engine import build_pre_match_prediction, InsufficientHistoryError, _historical_row_precedes_target
        from backend.app.recommendation_service import (
            build_historical_timeline, dedupe_historical_rows, dedupe_upcoming_matches,
            evaluate_prediction, history_before,
            is_european_competition, is_senior_competition, competition_family, parse_datetime,
        )
        from backend.app.v4.decisions import ensure_cache_table, recommendation_fingerprint
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=days_ahead)
        # Le scan peut coûter plusieurs dizaines de secondes à froid. Le cache
        # n'accélère jamais le premier calcul : il évite de le refaire à chaque
        # affichage, et la clé change dès qu'une entrée du scan change.
        cache_ttl_seconds = 300
        with connect(path) as cache_conn:
            ensure_cache_table(cache_conn)
            # La table de cotes est créée par le scan lui-même : la créer ici
            # garantit que l'empreinte du premier appel ne change pas au second.
            cache_conn.execute(
                """CREATE TABLE IF NOT EXISTS matchiq_odds_cache (
                    fixture_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, odds_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL, raw_events INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ok'
                )"""
            )
            cache_key = (
                f"recommendations:{int(days_ahead)}:{int(limit)}:{region.casefold()}"
                f":{(competition or '*').casefold()}:{int(include_non_senior)}"
                f":{depth}:{int(prediction_scope)}"
                f":{recommendation_fingerprint(cache_conn)}"
            )
            cached_row = None
            if not refresh:
                cached_row = cache_conn.execute(
                    "SELECT payload_json, computed_at, expires_at, duration_ms "
                    "FROM matchiq_decision_cache WHERE cache_key=?", (cache_key,),
                ).fetchone()
            if cached_row is not None:
                try:
                    expires = datetime.fromisoformat(str(cached_row[2]).replace("Z", "+00:00"))
                    if expires.tzinfo is None:
                        expires = expires.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    expires = now
                if expires > now:
                    payload = json.loads(cached_row[0])
                    payload["cache"] = {
                        "hit": True,
                        "computed_at": cached_row[1],
                        "expires_at": cached_row[2],
                        "duration_ms": cached_row[3],
                        "fingerprint": cache_key.rsplit(":", 1)[-1],
                        "ttl_seconds": cache_ttl_seconds,
                    }
                    return payload
        with connect(path) as conn:
            future_raw = [dict(r) for r in conn.execute("SELECT * FROM matches WHERE home_score IS NULL AND away_score IS NULL ORDER BY kickoff").fetchall()]
            history_raw = [dict(r) for r in conn.execute("SELECT * FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL ORDER BY kickoff DESC").fetchall()]
            odds_rows = []
            try:
                conn.execute("""CREATE TABLE IF NOT EXISTS matchiq_odds_cache (
                    fixture_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, odds_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL, raw_events INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ok'
                )""")
                odds_rows = [dict(r) for r in conn.execute("SELECT * FROM matchiq_odds_cache").fetchall()]
            except Exception:
                odds_rows = []
        future = []
        for match in future_raw:
            dt = parse_datetime(match.get("kickoff"))
            if not dt or dt < now or dt > end:
                continue
            if competition and str(match.get("competition") or "").casefold() != competition.casefold():
                continue
            if str(region).casefold() == "europe":
                if not is_european_competition(match.get("competition")):
                    continue
                if not include_non_senior and not is_senior_competition(match.get("competition")):
                    continue
            future.append(match)
        unique_future, future_duplicates = dedupe_upcoming_matches(future)
        unique_history, history_duplicates = dedupe_historical_rows(history_raw)
        # Put the most informative/soonest fixtures first and bound work to 1,500 matches per request.
        unique_future.sort(key=lambda m: (parse_datetime(m.get("kickoff")) or end, str(m.get("competition") or "")))
        truncated = max(0, len(unique_future) - 1500)
        scan = unique_future[:1500]
        odds_map = {}
        for row in sorted(odds_rows, key=lambda r: str(r.get("captured_at") or ""), reverse=True):
            try:
                entry = {
                    "captured_at": row["captured_at"],
                    "odds": json.loads(row["odds_json"] or "{}"),
                    "status": row.get("status"),
                    "source": "API-Football",
                    "fixture_id": str(row.get("fixture_id") or ""),
                }
                keys = {
                    str(row.get("match_id") or ""),
                    str(row.get("fixture_id") or ""),
                    f"api-football:{row.get('fixture_id')}" if row.get("fixture_id") else "",
                }
                for key in keys:
                    if key and key not in odds_map:
                        odds_map[key] = entry
            except (KeyError, TypeError, ValueError):
                continue
        # Portée du calcul : le mode `fast` ne calcule que les rencontres qui
        # ont réellement une cote (seules éligibles à une valeur) plus les plus
        # proches sans cote, pour borner le premier calcul. Il ne modifie aucune
        # probabilité : il réduit seulement le nombre de rencontres calculées.
        if depth == "fast":
            with_odds = [m for m in scan if str(m.get("id") or "") in odds_map
                         or str(m.get("id") or "").split(":", 1)[-1] in odds_map]
            without_odds = [m for m in scan if m not in with_odds]
            for candidate in without_odds[:prediction_scope]:
                with_odds.append(candidate)
            scan = with_odds
            scan_scope = {
                "depth": "fast",
                "candidates_with_odds": len(with_odds) - min(len(without_odds), prediction_scope),
                "nearest_without_odds": min(len(without_odds), prediction_scope),
                "skipped_out_of_scope": max(0, len(unique_future[:1500]) - len(scan)),
            }
        else:
            scan_scope = {"depth": "full", "candidates_with_odds": None,
                          "nearest_without_odds": None, "skipped_out_of_scope": 0}
        # Index local : une seule analyse de chaque date historique, puis
        # sélection par dichotomie. Le filtre ligne à ligne sur toute la
        # famille (jusqu'à plusieurs milliers de lignes par rencontre) était
        # le premier coût du calcul à froid.
        history_timeline = build_historical_timeline(unique_history)

        values = []
        skipped = {"insufficient_history":0, "model_error":0}
        for match in scan:
            target = parse_datetime(match.get("kickoff"))
            if not target:
                continue
            family = competition_family(match.get("competition"))
            relevant_history = history_before(
                history_timeline, family, match.get("kickoff")
            )
            try:
                prediction = build_pre_match_prediction(match, relevant_history)
                match_key = str(match.get("id") or "")
                odds_entry = odds_map.get(match_key) or odds_map.get(match_key.split(":", 1)[-1])
                values.append(evaluate_prediction(match, prediction, odds_entry))
            except InsufficientHistoryError:
                skipped["insufficient_history"] += 1
            except Exception:
                skipped["model_error"] += 1
        value_candidates = [
            v for v in values
            if v.get("real_odds_available")
            and v.get("status") == "value_potential"
            and v.get("value_bet_permitted") is True
            and v.get("model_calibrated") is True
        ]
        value_candidates.sort(key=lambda v: (v.get("ranking_score", 0), v.get("historical_results_used", 0)), reverse=True)
        # Prevent the same match appearing several times; each row represents one 1X2 selection.
        recommendations = value_candidates[:limit]
        prediction_only = [v for v in values if not v.get("real_odds_available")]
        prediction_only.sort(key=lambda v: (v.get("ranking_score", 0), v.get("probability", 0)), reverse=True)
        payload = {
            "status":"ok", "region":region, "window_start":now.isoformat(), "window_end":end.isoformat(),
            "matches_found":len(future_raw), "european_matches_in_window":len(future), "unique_matches_after_dedupe":len(unique_future),
            "duplicate_upcoming_matches_skipped":future_duplicates, "historical_rows_loaded":len(history_raw),
            "historical_duplicate_rows_ignored_in_analysis":history_duplicates, "matches_scanned":len(scan),
            "matches_truncated_by_scan_cap":truncated, "predictions_computed":len(values), "skipped":skipped,
            "prediction_scope": scan_scope,
            "value_potential_count":len(value_candidates), "recommendations":recommendations,
            "prediction_only_without_fresh_odds":prediction_only[:limit],
            "odds_available_but_no_value_call":[v for v in values if v.get("real_odds_available") and not v.get("value_bet_permitted")][:limit],
            "real_odds_are_required_for_value_status":True,
            "model_calibration_is_required_for_value_status":True,
            "model_warning":"Aucune value bet n'est autorisée sans calibration chronologique hors échantillon explicitement validée.",
            "odds_refresh_endpoint":"POST /api/sources/api-football/odds/refresh?days_ahead=7&max_calls=8",
            "note":"Les cotes fraîches peuvent être affichées séparément. Tant que la calibration indépendante n'est pas validée, aucune recommandation de value bet n'est émise.",
        }
        completed = datetime.now(timezone.utc)
        payload["cache"] = {
            "hit": False,
            "computed_at": completed.isoformat(),
            "expires_at": (completed + timedelta(seconds=cache_ttl_seconds)).isoformat(),
            "duration_ms": int((completed - now).total_seconds() * 1000),
            "fingerprint": cache_key.rsplit(":", 1)[-1],
            "ttl_seconds": cache_ttl_seconds,
        }
        with connect(path) as cache_conn:
            ensure_cache_table(cache_conn)
            cache_conn.execute(
                "INSERT OR REPLACE INTO matchiq_decision_cache"
                "(cache_key, payload_json, computed_at, expires_at, duration_ms) VALUES (?,?,?,?,?)",
                (cache_key, json.dumps(payload, ensure_ascii=False, default=str),
                 payload["cache"]["computed_at"], payload["cache"]["expires_at"],
                 payload["cache"]["duration_ms"]),
            )
            # Un changement d'empreinte rend l'ancienne entrée définitivement
            # inutilisable : la conserver ne ferait que gonfler la table.
            prefix = cache_key.rsplit(":", 1)[0] + ":%"
            cache_conn.execute(
                "DELETE FROM matchiq_decision_cache WHERE cache_key LIKE ? AND cache_key <> ?",
                (prefix, cache_key),
            )
            cache_conn.commit()
        return payload

    @app.get("/api/history/summary")
    def historical_data_summary():
        with connect(path) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM historical_matches"
            ).fetchone()[0]
            date_range = conn.execute(
                "SELECT MIN(kickoff), MAX(kickoff) FROM historical_matches"
            ).fetchone()
            groups = conn.execute("""
                SELECT competition, COUNT(*) AS matches,
                       MIN(kickoff) AS oldest_match,
                       MAX(kickoff) AS newest_match
                FROM historical_matches
                GROUP BY competition
                ORDER BY matches DESC, competition
            """).fetchall()

        return {
            "count": total,
            "oldest_match": date_range[0],
            "newest_match": date_range[1],
            "competitions": [dict(row) for row in groups],
        }

    @app.post("/api/sources/openligadb/import-upcoming")
    def import_upcoming_openligadb(body: OpenLigaBulkImportRequest):
        """Import upcoming fixtures from multiple selected competitions in one action."""
        shortcuts = list(dict.fromkeys(str(x).strip().lower() for x in body.league_shortcuts))
        if not shortcuts or any(not x or len(x) > 20 or not x.replace("-", "").isalnum() for x in shortcuts):
            raise HTTPException(status_code=422, detail="Un ou plusieurs codes de compétition sont invalides.")
        if len(shortcuts) > 12:
            raise HTTPException(status_code=422, detail="Sélectionne 12 compétitions maximum par import.")

        try:
            catalog = fetch_openligadb_available_leagues(body.season)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        available = {str(item.get("league_shortcut", "")).lower() for item in catalog}
        invalid = [shortcut for shortcut in shortcuts if shortcut not in available]
        if invalid:
            raise HTTPException(
                status_code=422,
                detail={"message": "Certaines compétitions ne sont pas répertoriées par OpenLigaDB pour cette saison.", "invalid_shortcuts": invalid, "season": body.season},
            )

        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(days=body.days_ahead)
        selected_matches: dict[str, dict] = {}
        failures: list[dict[str, str]] = []
        league_counts: list[dict[str, object]] = []
        successes = 0
        for shortcut in shortcuts:
            try:
                fetched = fetch_openligadb_season_matches(shortcut, body.season)
                successes += 1
                upcoming_for_league = 0
                for match in fetched:
                    kickoff = parse_provider_datetime(match.get("kickoff", ""))
                    if kickoff is None or kickoff < now or kickoff > cutoff:
                        continue
                    selected_matches[match["id"]] = match
                    upcoming_for_league += 1
                league_counts.append({"league_shortcut": shortcut, "matches_in_window": upcoming_for_league})
            except (ProviderError, ValueError) as exc:
                failures.append({"league_shortcut": shortcut, "error": str(exc)})
                league_counts.append({"league_shortcut": shortcut, "matches_in_window": 0, "error": str(exc)})

        if successes == 0 and failures:
            raise HTTPException(status_code=502, detail={"message": "Aucune compétition n'a pu être importée.", "failures": failures})

        matches = list(selected_matches.values())
        if matches:
            with connect(path) as conn:
                conn.executemany(
                    """INSERT INTO matches (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
                       VALUES (:id, :competition, :home_team, :away_team, :kickoff, :home_score, :away_score, :data_source, :updated_at)
                       ON CONFLICT(id) DO UPDATE SET
                         competition=excluded.competition, home_team=excluded.home_team, away_team=excluded.away_team,
                         kickoff=excluded.kickoff, home_score=excluded.home_score, away_score=excluded.away_score,
                         data_source=excluded.data_source, updated_at=excluded.updated_at""",
                    matches,
                )

        return {
            "status": "ok", "source": "OpenLigaDB", "season": body.season,
            "days_ahead": body.days_ahead, "selected_competitions": shortcuts,
            "competitions_processed": successes, "matches_found": len(matches),
            "matches_upserted": len(matches), "window_start_utc": now.isoformat(timespec="seconds"),
            "window_end_utc": cutoff.isoformat(timespec="seconds"),
            "per_competition": league_counts, "failures": failures,
            "real_odds_available": False, "player_statistics_available": False,
            "note": "Les calendriers ont été importés. Cela augmente le nombre de matchs disponibles à analyser, mais ne fournit pas automatiquement les cotes bookmaker ni les statistiques individuelles. Répète l'import avec d'autres compétitions si nécessaire.",
        }

    @app.post("/api/sources/openligadb/sync")
    def sync_openligadb(body: OpenLigaSyncRequest):
        try:
            matches = fetch_openligadb_matches(body.league_shortcut, body.season, body.group_order_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not matches:
            return {"status": "ok", "imported": 0, "note": "Aucun match retourné pour cette compétition, saison et journée. Vérifie le code de compétition et la saison.", "source": "OpenLigaDB"}
        with connect(path) as conn:
            conn.executemany(
                """INSERT INTO matches (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
                   VALUES (:id, :competition, :home_team, :away_team, :kickoff, :home_score, :away_score, :data_source, :updated_at)
                   ON CONFLICT(id) DO UPDATE SET
                     competition=excluded.competition, home_team=excluded.home_team, away_team=excluded.away_team,
                     kickoff=excluded.kickoff, home_score=excluded.home_score, away_score=excluded.away_score,
                     data_source=excluded.data_source, updated_at=excluded.updated_at""",
                matches,
            )
        return {"status": "ok", "imported": len(matches), "source": "OpenLigaDB", "season": body.season,
                "league_shortcut": body.league_shortcut, "group_order_id": body.group_order_id,
                "note": "Matchs importés. Ils ne contiennent pas nécessairement les cotes ni les statistiques joueurs."}


    @app.get("/api/predictions/pre-match/{match_id}")
    def pre_match_prediction(match_id: str):
        with connect(path) as conn:
            row = conn.execute(
                "SELECT * FROM matches WHERE id = ?", (match_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Match introuvable.")
            match = dict(row)

            if match.get("home_score") is not None and match.get("away_score") is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Ce match possède déjà un score : l'analyse pré-match est refusée.",
                )

            if not match.get("kickoff"):
                raise HTTPException(status_code=422, detail="Date du match absente.")

            # P0 : plus aucune prédiction sur un match déjà commencé.
            kickoff_dt = None
            try:
                kickoff_dt = datetime.fromisoformat(
                    str(match["kickoff"]).replace("Z", "+00:00")
                )
                if kickoff_dt.tzinfo is None:
                    kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                kickoff_dt = None
            if kickoff_dt is None:
                raise HTTPException(status_code=422, detail="Date du match invalide.")
            if kickoff_dt <= datetime.now(timezone.utc):
                raise HTTPException(
                    status_code=409,
                    detail="Ce match a déjà commencé : la prédiction pré-match est refusée.",
                )

            # Seules les colonnes utiles et la famille de compétition sont
            # chargées : les 31 000 lignes brutes ne doivent pas être copiées
            # en mémoire pour chaque requête concurrente.
            historical_rows = load_relevant_historical_rows(
                conn, match.get("competition"), match["kickoff"]
            )
            from backend.app.v3.temporal import filter_finished_history

            historical_rows = filter_finished_history(historical_rows, match["kickoff"])

        # Contexte unifié (fusion joueurs/équipes). Jamais bloquant : si la
        # couche 2.0 n'est pas initialisée, le moteur collectif reste utilisé.
        context_payload = None
        try:
            from backend.app.v2.unified_context import build_context

            with connect(path) as context_conn:
                context_payload = build_context(context_conn, match).as_dict()
        except Exception as exc:  # noqa: BLE001 - dégradation explicite
            context_payload = {"mode": "unavailable", "error": type(exc).__name__}

        try:
            prediction = build_pre_match_prediction(
                match, historical_rows,
                context=context_payload if context_payload.get("mode") != "unavailable" else None,
            )
        except InsufficientHistoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

        # Journal immuable : écrit avant le coup d'envoi, jamais bloquant.
        try:
            from backend.app.v2.journal import record_predictions

            with connect(path) as conn:
                record_predictions(
                    conn, match, prediction,
                    mode=(context_payload or {}).get("mode"),
                    coverage=((context_payload or {}).get("coverage") or {}).get("results", 0) / 30.0,
                )
        except Exception:  # noqa: BLE001
            pass

        prediction["unified_context"] = context_payload
        return prediction

    @app.post("/api/analysis/report")
    def analysis_report(body: ReportRequest):
        return make_report(body)

    @app.post("/api/analyst/chat")
    def analyst_chat(body: ChatRequest):
        started = time.perf_counter()
        report_started = time.perf_counter()
        report = make_report(body)
        report_ms = (time.perf_counter() - report_started) * 1000
        history = [turn.model_dump() for turn in body.history]
        validation: dict = {"status": "not_run", "violation": None, "rules": []}
        rejected_answer = None
        llm_ms = 0.0
        validation_ms = 0.0
        fallback_ms = 0.0
        generation_started = time.perf_counter()
        if body.mode == "llm":
            validation["rules"] = [
                "date exacte du coup d'envoi", "décomptes de forme fournis",
                "disponibilité non inventée", "composition non inventée",
                "statistiques tactiques présentes", "cote certifiée",
                "conflit de sources respecté", "match terminé non présenté comme futur",
                "xG présent ou explicitement indisponible", "réponse non tronquée",
            ]
            try:
                llm_started = time.perf_counter()
                answer = ask_ollama(body.message, report, history)
                llm_ms = (time.perf_counter() - llm_started) * 1000
                validation_started = time.perf_counter()
                violation = _llm_traceability_violation(answer, report)
                validation_ms = (time.perf_counter() - validation_started) * 1000
                if violation:
                    rejected_answer = answer
                    raise RuntimeError(
                        f"réponse LLM rejetée par le contrôle de traçabilité : {violation}"
                    )
                validation.update({
                    "status": "passed", "violation": None,
                    "checks": len(validation["rules"]),
                })
                mode = "ollama_local"
                note = (
                    f"Mode LLM expérimental : réponse de {OLLAMA_MODEL} contrôlée par "
                    "les règles de traçabilité. Les probabilités restent non calibrées."
                )
            except Exception as exc:
                # Filet de sécurité : toute panne de génération (réseau, modèle
                # absent, réponse illisible, contrôle de traçabilité) donne le
                # repli déterministe, jamais une erreur 500 ni une réponse non
                # contrôlée.
                if llm_ms == 0.0 and 'llm_started' in locals():
                    llm_ms = (time.perf_counter() - llm_started) * 1000
                fallback_started = time.perf_counter()
                answer = deterministic_chat_reply(body.message, report, body.behavior)
                fallback_ms = (time.perf_counter() - fallback_started) * 1000
                validation.update({
                    "status": "rejected", "violation": str(exc),
                    "rejected_response_sha256": hashlib.sha256(
                        (rejected_answer or "").encode("utf-8")
                    ).hexdigest() if rejected_answer else None,
                    "rejected_response_chars": len(rejected_answer or ""),
                })
                mode = "deterministic_fallback"
                note = f"Réponse LLM refusée ; repli déterministe : {exc}"
        else:
            fallback_started = time.perf_counter()
            answer = deterministic_chat_reply(body.message, report, body.behavior)
            fallback_ms = (time.perf_counter() - fallback_started) * 1000
            mode = "deterministic"
            validation.update({
                "status": "not_run",
                "reason": "mode déterministe demandé ; aucun LLM appelé",
            })
            note = "Mode déterministe par défaut : aucune génération LLM, faits issus du rapport."

        generation_ms = (time.perf_counter() - generation_started) * 1000
        payload = {
            "answer": answer, "mode": mode, "requested_mode": body.mode,
            "model": OLLAMA_MODEL if mode == "ollama_local" else None,
            "note": note, "validation": validation,
            "factuality": _factuality_envelope(report),
            "report_breakdown_ms": report.get("generation_timings_ms") or {},
            "timings_ms": {
                "report_build": round(report_ms, 3),
                "llm": round(llm_ms, 3),
                "validation": round(validation_ms, 3),
                "fallback": round(fallback_ms, 3),
                "generation_total": round(generation_ms, 3),
                "request_total": round((time.perf_counter() - started) * 1000, 3),
                "note": "Les temps incluent la construction du rapport ; la sérialisation FastAPI est hors mesure.",
            },
            "context": {
                "report_chars": len(report.get("report_text") or ""),
                "context_bytes": len(json.dumps(report, ensure_ascii=False, default=str).encode("utf-8")),
            },
            "report_source_label": report["source_label"], "limitations": report["limitations"],
        }
        return payload

    # ------------------------------------------------------------------
    # MatchIQ 2.0 — contexte unifié, couverture, journal, validation.
    # ------------------------------------------------------------------
    @app.get("/api/v2/analysis/{match_id}/context")
    def v2_match_context(match_id: str):
        from backend.app.v2.unified_context import build_context

        with connect(path) as conn:
            row = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Match introuvable.")
            match = dict(row)
            try:
                return build_context(conn, match).as_dict()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/v2/coverage")
    def v2_coverage():
        from backend.app.v2.player_intelligence import intelligence_coverage
        from backend.app.v2.player_registry import player_coverage
        from backend.app.v2.schema import registry_counts
        from backend.app.v2.unified_context import coverage_report

        with connect(path) as conn:
            return {
                "registry": registry_counts(conn),
                "players": player_coverage(conn),
                "player_intelligence": intelligence_coverage(conn),
                "contexts": coverage_report(conn),
            }

    @app.get("/api/v2/journal")
    def v2_journal(limit: int = Query(default=200, ge=1, le=2000)):
        from backend.app.v2.journal import journal_summary

        with connect(path) as conn:
            rows = [
                dict(r) for r in conn.execute(
                    "SELECT p.*, o.settled, o.brier, o.log_loss FROM predictions p "
                    "LEFT JOIN prediction_outcomes o ON o.prediction_id=p.prediction_id "
                    "WHERE p.is_backtest=0 ORDER BY p.created_at DESC LIMIT ?",
                    (limit,),
                )
            ]
            return {"summary": journal_summary(conn), "predictions": rows}

    @app.post("/api/v2/journal/settle")
    def v2_journal_settle():
        from backend.app.v2.journal import settle_all_finished

        with connect(path) as conn:
            return settle_all_finished(conn)

    @app.get("/api/v2/validation")
    def v2_validation():
        """Dernier backtest enregistré + état de calibration."""
        import json as _json

        reports = sorted(
            (Path(__file__).resolve().parents[2] / "reports").glob("matchiq_v2_backtest_*/summary.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        latest = _json.loads(reports[0].read_text(encoding="utf-8")) if reports else None
        with connect(path) as conn:
            from backend.app.v2.journal import journal_summary

            calibrations = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM calibration_models ORDER BY created_at DESC LIMIT 20"
                )
            ]
            return {
                "latest_backtest": latest,
                "live_journal": journal_summary(conn),
                "calibrations": calibrations,
            }

    @app.get("/api/v2/refresh/status")
    def v2_refresh_status():
        """Âge réel des données. Lecture seule : aucun appel réseau."""
        from backend.app.v2.refresh import staleness

        with connect(path) as conn:
            return staleness(conn)

    @app.post("/api/v2/refresh/run")
    def v2_refresh_run(
        job: str = Query(default="all"),
        force: bool = Query(default=False),
        dry_run: bool = Query(default=False),
    ):
        """Exécute les tâches d'actualisation (idempotent, sans dépense).

        `job=all` saute les tâches encore fraîches ; `force=true` les relance.
        """
        from backend.app.v2.refresh import JOBS, run_refresh

        selected = None if job == "all" else [job]
        if selected and selected[0] not in JOBS:
            raise HTTPException(status_code=400, detail=f"Tâche inconnue : {job}")
        with connect(path) as conn:
            return run_refresh(
                conn, jobs=selected, dry_run=dry_run, force=force, db_path=str(path)
            )

    @app.get("/api/v2/teams")
    def v2_teams():
        """Équipes disposant réellement d'un effectif de données individuelles."""
        with connect(path) as conn:
            rows = conn.execute(
                "SELECT p.canonical_team_id team_id, t.canonical_name name, "
                "COUNT(DISTINCT p.player_key) players "
                "FROM players p LEFT JOIN teams t ON t.team_id = p.canonical_team_id "
                "WHERE length(coalesce(p.canonical_team_id,''))>0 "
                "GROUP BY 1 ORDER BY 3 DESC"
            ).fetchall()
            return {
                "teams": [
                    {"team_id": r["team_id"], "name": r["name"] or r["team_id"],
                     "players": r["players"]}
                    for r in rows
                ]
            }

    @app.get("/api/v2/matches/upcoming")
    def v2_upcoming_matches(limit: int = Query(default=20, ge=1, le=100)):
        """Matchs à venir réellement présents en base (aucune donnée inventée)."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with connect(path) as conn:
            rows = conn.execute(
                "SELECT id, competition, home_team, away_team, kickoff FROM matches "
                "WHERE kickoff > ? AND home_score IS NULL ORDER BY kickoff LIMIT ?",
                (now_iso, limit),
            ).fetchall()
            return {
                "matches": [
                    {"id": r["id"], "competition": r["competition"],
                     "home_team": r["home_team"], "away_team": r["away_team"],
                     "kickoff": r["kickoff"]}
                    for r in rows
                ]
            }

    @app.get("/api/v2/players/{player_key}/profile")
    def v2_player_profile(player_key: str, as_of: str | None = Query(default=None)):
        """Profil individuel réel : forme, par 90, poste, fiabilité, incertitude."""
        from backend.app.v2.player_intelligence import build_profile

        with connect(path) as conn:
            profile = build_profile(
                conn, player_key,
                as_of or datetime.now(timezone.utc).isoformat(),
            )
            if profile is None:
                raise HTTPException(status_code=404, detail="Joueur introuvable.")
            payload = profile.as_dict()
            payload["model_version"] = "player-v2.1"
            return payload

    @app.get("/api/v2/teams/{team_id}/squad")
    def v2_team_squad(team_id: str, as_of: str | None = Query(default=None)):
        """Effectif évalué : XI de référence, XI probable et changements."""
        from backend.app.v2.player_intelligence import team_pool
        from backend.app.v2.unified_context import select_xi

        with connect(path) as conn:
            pool = team_pool(
                conn, team_id, as_of or datetime.now(timezone.utc).isoformat()
            )
            if not pool:
                raise HTTPException(status_code=404, detail="Aucun joueur évaluable pour cette équipe.")
            selection = select_xi(pool)
            return {
                "team_id": team_id,
                "as_of": as_of,
                "players": [p.as_dict() for p in pool],
                "xi": selection.as_dict(),
            }

    @app.get("/api/v3/competitions/state")
    def v3_competitions_state(
        days_upcoming: int = Query(default=14, ge=1, le=60),
        min_results: int = Query(default=50, ge=0),
    ):
        """Situation actuelle de chaque compétition, calculée depuis la base locale."""
        from backend.app.v3.competition_state import competition_state

        with connect(path) as conn:
            return competition_state(
                conn, days_upcoming=days_upcoming, min_results=min_results
            )

    @app.get("/api/v3/decision/{match_id}")
    def v3_match_decision(match_id: str):
        """Probabilités du modèle confrontées aux cotes réelles, avec verdict."""
        from backend.app.prediction_engine import InsufficientHistoryError
        from backend.app.v3.decision import build_decision
        from backend.app.v3.learning import validated_models
        from backend.app.v3.model_inputs import predict

        with connect(path) as conn:
            row = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Match introuvable.")
            match = dict(row)
            if match.get("home_score") is not None and match.get("away_score") is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Ce match possède déjà un score : la décision pré-match est refusée.",
                )
            kickoff = None
            try:
                kickoff = datetime.fromisoformat(
                    str(match.get("kickoff") or "").replace("Z", "+00:00")
                )
                if kickoff.tzinfo is None:
                    kickoff = kickoff.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                kickoff = None
            if kickoff is None:
                raise HTTPException(status_code=422, detail="Date du match invalide.")
            if kickoff <= datetime.now(timezone.utc):
                raise HTTPException(
                    status_code=409,
                    detail="Ce match a déjà commencé : la décision pré-match est refusée.",
                )
            analysis_as_of = datetime.now(timezone.utc).isoformat()
            try:
                prediction = predict(conn, match, as_of=analysis_as_of)
            except InsufficientHistoryError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            return build_decision(
                conn, match, prediction, calibration=validated_models(conn)
            )

    @app.get("/api/v3/decisions/upcoming")
    def v3_decisions_upcoming(
        limit: int = Query(default=5, ge=1, le=25),
        competition: str | None = Query(default=None),
        refresh: bool = Query(default=False),
        ttl_seconds: int = Query(default=300, ge=1, le=3600),
    ):
        """Verdicts sur les prochains matchs : ce qu'il vaut mieux éviter est explicite."""
        from backend.app.v4.decisions import get_upcoming

        with connect(path) as conn:
            return get_upcoming(
                conn,
                limit=limit,
                competition=competition,
                ttl_seconds=ttl_seconds,
                refresh=refresh,
            )

    @app.get("/api/v3/calibration")
    def v3_calibration_status():
        """État de la calibration : modèles validés et volume de prédictions réglées."""
        from backend.app.v2.journal import JOURNAL_MARKETS
        from backend.app.v3.learning import load_samples, validated_models

        with connect(path) as conn:
            models = validated_models(conn)
            samples = {
                market: {
                    "live": len(load_samples(conn, market, is_backtest=0)),
                    "backtest": len(load_samples(conn, market, is_backtest=1)),
                }
                for market in JOURNAL_MARKETS
            }
        return {
            "status": models["status"],
            "validated_markets": models["validated_markets"],
            "value_eligible_markets": models.get("value_eligible_markets", []),
            "models": models["models"],
            "samples": samples,
            "method": "platt",
            "note": (
                "`validated_markets` liste les calibrations hors échantillon "
                "retenues ; `value_eligible_markets` exige en plus un gain de "
                "Brier et de log loss. Une calibration `identity` est donc "
                "affichée comme calibrée, mais ne suffit pas à publier une value."
            ),
        }

    @app.post("/api/v3/calibration/run")
    def v3_calibration_run(
        market: str | None = Query(default=None),
        source: str = Query(default="live", pattern="^(live|backtest|all)$"),
    ):
        """Ajuste et enregistre les calibrations (validées ou rejetées)."""
        from backend.app.v2.journal import JOURNAL_MARKETS
        from backend.app.v3.learning import calibrate_market

        markets = [market] if market else list(JOURNAL_MARKETS)
        flag = None if source == "all" else (0 if source == "live" else 1)
        with connect(path) as conn:
            results = [calibrate_market(conn, m, is_backtest=flag) for m in markets]
        return {
            "results": results,
            "validated": [r["market"] for r in results if r.get("status") == "validated"],
            "rejected": [r["market"] for r in results if r.get("status") == "rejected"],
            "insufficient": [r["market"] for r in results if str(r.get("status", "")).startswith("insufficient")],
        }

    # MATCHIQ_SAME_ORIGIN_FRONTEND_V1
    frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app


app = create_app()
