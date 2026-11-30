from __future__ import annotations

"""Fusion prudente des compositions/absences avec liens d'identifiants inter-sources.

Priorité réseau : KickoffAPI gratuit, puis API-Football gratuit. StrikerAPI n'est
jamais appelé par ce module. Les réponses sont mises en cache dans SQLite.
"""

import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

from backend.app import kickoffapi_provider


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    aliases = {
        "man utd": "manchester united", "man united": "manchester united",
        "man city": "manchester city", "inter milan": "inter",
        "internazionale": "inter", "paris saint germain": "psg",
        "paris sg": "psg", "atletico de madrid": "atletico madrid",
        "ath madrid": "atletico madrid", "bayern munich": "bayern munchen",
        "spurs": "tottenham", "tottenham hotspur": "tottenham",
        "olympique lyonnais": "lyon", "olympique de marseille": "marseille",
        "sporting lisbon": "sporting cp", "brighton and hove albion": "brighton",
        "newcastle united": "newcastle", "west ham united": "west ham",
    }
    text = aliases.get(text, text)
    ignored = {"fc", "cf", "sc", "afc", "ac", "club", "football", "the", "de", "of"}
    return " ".join(token for token in text.split() if token not in ignored)


def _team_score(left: Any, right: Any) -> float:
    a, b = _norm(left), _norm(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _match_fixture(local: dict, source: dict, max_hours: float = 3.0) -> bool:
    home = source.get("home") or (source.get("teams") or {}).get("home") or {}
    away = source.get("away") or (source.get("teams") or {}).get("away") or {}
    if not isinstance(home, dict) or not isinstance(away, dict):
        return False
    source_home, source_away = home.get("name"), away.get("name")
    # Ne jamais accepter une permutation domicile/extérieur.
    if _team_score(local.get("home_team"), source_home) < 0.93:
        return False
    if _team_score(local.get("away_team"), source_away) < 0.93:
        return False
    local_dt = _iso(local.get("kickoff"))
    source_dt = _iso(source.get("date") or source.get("starts_at") or source.get("kickoff"))
    return bool(local_dt and source_dt and abs((local_dt - source_dt).total_seconds()) <= max_hours * 3600)


def _ensure(db_path: Path) -> None:
    # sqlite3.Connection context managers commit/rollback but do not close;
    # closing() is required to avoid leaking a connection on every report.
    with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
        conn.execute("PRAGMA busy_timeout=30000")
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS matchiq_source_fixture_links (
                    match_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    external_fixture_id TEXT NOT NULL,
                    linked_at TEXT NOT NULL,
                    match_method TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    PRIMARY KEY(provider, external_fixture_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_matchiq_source_links_match ON matchiq_source_fixture_links(match_id)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS matchiq_provider_data_cache (
                    cache_key TEXT PRIMARY KEY,
                    match_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_matchiq_provider_cache_match ON matchiq_provider_data_cache(match_id, provider)")


def register_source_link(db_path: Path, match_id: str, provider: str, external_fixture_id: str,
                         *, method: str, confidence: float = 1.0) -> bool:
    """Ajoute un lien sans jamais réaffecter un ID externe déjà relié ailleurs."""
    _ensure(db_path)
    with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
        conn.execute("PRAGMA busy_timeout=30000")
        with conn:
            row = conn.execute(
                "SELECT match_id FROM matchiq_source_fixture_links WHERE provider=? AND external_fixture_id=?",
                (str(provider), str(external_fixture_id)),
            ).fetchone()
            if row and str(row[0]) != str(match_id):
                return False
            conn.execute("""
                INSERT INTO matchiq_source_fixture_links
                    (match_id, provider, external_fixture_id, linked_at, match_method, confidence)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, external_fixture_id) DO UPDATE SET
                    linked_at=excluded.linked_at, match_method=excluded.match_method,
                    confidence=excluded.confidence
            """, (str(match_id), str(provider), str(external_fixture_id), _utc_now().isoformat(), method, float(confidence)))
    return True


def get_source_links(db_path: Path, match_id: str) -> list[dict]:
    _ensure(db_path)
    with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM matchiq_source_fixture_links WHERE match_id=? ORDER BY provider",
            (str(match_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def _cache_key(provider: str, endpoint: str, match_id: str) -> str:
    return f"{provider}|{endpoint}|{match_id}"


def _cached_call(
    db_path: Path, match_id: str, provider: str, endpoint: str, ttl_seconds: int,
    fetcher: Callable[[], tuple[Any, dict]],
    *,
    cache_identity: str | None = None,
) -> dict:
    _ensure(db_path)
    key = _cache_key(provider, endpoint, cache_identity or match_id)
    with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT payload_json, metadata_json, captured_at FROM matchiq_provider_data_cache WHERE cache_key=?",
            (key,),
        ).fetchone()
    if row:
        captured = _iso(row["captured_at"])
        try:
            cached_payload = json.loads(row["payload_json"])
            cached_metadata = json.loads(row["metadata_json"])
            is_cached_error = isinstance(cached_metadata, dict) and cached_metadata.get("cache_error")
            effective_ttl = min(ttl_seconds, 15 * 60) if is_cached_error else ttl_seconds
            if captured and (_utc_now() - captured).total_seconds() <= effective_ttl:
                if is_cached_error:
                    return {
                        "status": "error", "data": None, "metadata": cached_metadata,
                        "captured_at": row["captured_at"], "cached": True,
                        "error": cached_metadata.get("error", "Erreur fournisseur précédemment rencontrée."),
                        "http_status": cached_metadata.get("http_status"),
                        "error_code": cached_metadata.get("error_code"),
                    }
                return {
                    "status": "cached",
                    "data": cached_payload,
                    "metadata": cached_metadata,
                    "captured_at": row["captured_at"],
                    "cached": True,
                }
        except (ValueError, TypeError):
            pass
    try:
        payload, metadata = fetcher()
        captured = _utc_now().isoformat()
        with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
            with conn:
                conn.execute("""
                    INSERT INTO matchiq_provider_data_cache
                    (cache_key, match_id, provider, endpoint, payload_json, metadata_json, captured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json=excluded.payload_json, metadata_json=excluded.metadata_json,
                    captured_at=excluded.captured_at
            """, (
                key, str(match_id), provider, endpoint,
                json.dumps(payload, ensure_ascii=False, default=str),
                json.dumps(metadata or {}, ensure_ascii=False, default=str), captured,
            ))
        return {"status": "fresh", "data": payload, "metadata": metadata or {}, "captured_at": captured, "cached": False}
    except Exception as exc:
        # Cache négatif court : évite de répéter la même requête refusée à chaque
        # message de chat, tout en permettant une nouvelle tentative après 15 min.
        captured = _utc_now().isoformat()
        error_metadata = {
            "cache_error": True,
            "error": str(exc)[:300],
            "http_status": getattr(exc, "status_code", None),
            "error_code": getattr(exc, "code", None),
        }
        try:
            with closing(sqlite3.connect(str(db_path), timeout=30)) as conn:
                with conn:
                    conn.execute("""
                        INSERT INTO matchiq_provider_data_cache
                        (cache_key, match_id, provider, endpoint, payload_json, metadata_json, captured_at)
                        VALUES (?, ?, ?, ?, 'null', ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            payload_json='null', metadata_json=excluded.metadata_json,
                            captured_at=excluded.captured_at
                    """, (key, str(match_id), provider, endpoint,
                          json.dumps(error_metadata, ensure_ascii=False), captured))
        except sqlite3.Error:
            pass
        return {
            "status": "error", "data": None, "metadata": error_metadata,
            "captured_at": captured, "cached": False, **error_metadata,
        }


def _find_or_link_kickoff_fixture(db_path: Path, match: dict) -> dict:
    match_id = str(match.get("id") or "")
    kickoff = _iso(match.get("kickoff"))
    if not kickoff:
        return {"status": "invalid_kickoff", "fixture_id": None}
    start = (kickoff - timedelta(days=1)).date().isoformat()
    end = (kickoff + timedelta(days=1)).date().isoformat()

    # Un seul appel de calendrier pour une même fenêtre de dates, même si
    # plusieurs rencontres de cette fenêtre sont analysées.
    lookup_cache_id = f"date-window:{start}:{end}"
    def fetch_lookup():
        rows, metadata = kickoffapi_provider.fetch_fixtures(start, end)
        return {"items": rows}, metadata
    lookup = _cached_call(
        db_path, lookup_cache_id, "kickoffapi", "fixture_lookup", 12 * 3600, fetch_lookup,
    )
    if lookup.get("status") not in {"fresh", "cached"}:
        return {"status": "lookup_error", "fixture_id": None,
                "error": lookup.get("error", "Lookup KickoffAPI indisponible.")}

    fixtures = (lookup.get("data") or {}).get("items") or []
    links = get_source_links(db_path, match_id)
    existing = next((x for x in links if x["provider"] == "kickoffapi"), None)
    if existing:
        candidates = [row for row in fixtures if str(row.get("id") or "") == str(existing["external_fixture_id"])]
        if len(candidates) == 1:
            return {"status": "linked", "fixture_id": str(existing["external_fixture_id"]),
                    "match_method": existing["match_method"], "fixture": candidates[0],
                    "lookup_metadata": lookup.get("metadata") or {}}
        return {"status": "linked_but_fixture_not_in_window", "fixture_id": str(existing["external_fixture_id"]),
                "match_method": existing["match_method"], "fixture": None}

    candidates = [row for row in fixtures if _match_fixture(match, row)]
    if len(candidates) == 0:
        return {"status": "not_found", "fixture_id": None,
                "lookup_metadata": lookup.get("metadata") or {}}
    if len(candidates) > 1:
        return {"status": "ambiguous", "fixture_id": None, "candidate_count": len(candidates),
                "lookup_metadata": lookup.get("metadata") or {}}
    fixture = candidates[0]
    fixture_id = str(fixture.get("id") or "").strip()
    if not fixture_id:
        return {"status": "missing_external_id", "fixture_id": None}
    registered = register_source_link(db_path, match_id, "kickoffapi", fixture_id,
                                       method="strict_teams_and_kickoff", confidence=1.0)
    if not registered:
        return {"status": "linked_elsewhere", "fixture_id": None,
                "error": "Cet identifiant KickoffAPI est déjà relié à une autre rencontre locale ; aucune fusion n'a été faite."}
    return {"status": "linked", "fixture_id": fixture_id,
            "match_method": "strict_teams_and_kickoff", "fixture": fixture,
            "lookup_metadata": lookup.get("metadata") or {}}


def _lineup_team_name(row: dict) -> str:
    team = row.get("team") if isinstance(row.get("team"), dict) else {}
    return str(team.get("name") or row.get("team_name") or "")


def _lineup_players(row: dict) -> list[str]:
    raw = row.get("startXI") or row.get("start_xi") or row.get("starting_xi") or row.get("players") or []
    names: list[str] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        player = entry.get("player") if isinstance(entry.get("player"), dict) else entry
        name = str(player.get("name") or player.get("player_name") or "").strip()
        if name:
            names.append(_norm(name))
    return sorted(set(names))


def _lineup_signature(rows: list[dict]) -> dict[str, list[str]]:
    signatures: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        team = _norm(_lineup_team_name(row))
        players = _lineup_players(row)
        if team and players:
            signatures[team] = players
    return signatures


def _compare_lineups(by_source: dict[str, dict]) -> dict:
    usable = {
        source: result.get("data")
        for source, result in by_source.items()
        if isinstance(result, dict) and result.get("status") in {"fresh", "cached"}
        and isinstance(result.get("data"), list) and result.get("data")
    }
    if not usable:
        return {"status": "unavailable", "sources_with_lineups": [], "agreement": None,
                "message": "Aucune composition publiée par les fournisseurs consultés. Cela ne signifie pas qu'aucun joueur n'est absent."}
    if len(usable) == 1:
        provider = next(iter(usable))
        return {"status": "single_source", "sources_with_lineups": [provider], "agreement": None,
                "message": "Composition publiée par une seule source ; elle n'a pas été recoupée."}
    signatures = {source: _lineup_signature(rows) for source, rows in usable.items()}
    sources = list(signatures)
    comparable = set.intersection(*(set(x) for x in signatures.values())) if signatures else set()
    if not comparable:
        return {"status": "not_comparable", "sources_with_lineups": sources, "agreement": None,
                "message": "Les sources ne fournissent pas de listes de titulaires comparables par équipe."}
    same = all(signatures[sources[0]].get(team) == signatures[source].get(team)
               for source in sources[1:] for team in comparable)
    partial = any(set(signatures[source]) != comparable for source in sources)
    if not same:
        status = "source_conflict"
        message = "Les titulaires diffèrent entre les sources : MatchIQ conserve les deux versions et ne choisit pas arbitrairement."
    elif partial:
        status = "partial_agreement"
        message = "Les listes concordent pour les équipes comparables ; les équipes manquantes restent non vérifiées."
    else:
        status = "cross_source_agreement"
        message = "Les titulaires sont identiques dans les sources consultées. Cela ne prouve pas que leurs données proviennent de fournisseurs primaires indépendants."
    return {"status": status, "sources_with_lineups": sources,
            "teams_compared": sorted(comparable), "agreement": bool(same), "message": message}


def _extract_absences(provider: str, rows: list[dict]) -> list[dict]:
    output = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        player = row.get("player") if isinstance(row.get("player"), dict) else {}
        team = row.get("team") if isinstance(row.get("team"), dict) else {}
        name = str(player.get("name") or row.get("player_name") or "").strip()
        if not name:
            continue
        reason = str(row.get("reason") or player.get("reason") or row.get("type") or player.get("type") or "Non précisé").strip()
        reason_norm = _norm(reason)
        if any(term in reason_norm for term in ("suspend", "ban", "disciplin", "red card")):
            category = "suspension"
        elif any(term in reason_norm for term in ("injur", "muscle", "knee", "hamstring", "ankle", "illness", "fitness")):
            category = "injury"
        else:
            category = "unspecified_absence"
        output.append({
            "player": name,
            "player_key": _norm(name),
            "team": str(team.get("name") or row.get("_matchiq_team_name") or row.get("team_name") or "").strip(),
            "team_key": _norm(team.get("name") or row.get("_matchiq_team_name") or row.get("team_name") or ""),
            "category": category,
            "reason": reason,
            "start": row.get("start"),
            "end": row.get("end"),
            "fixture_id": row.get("fixtureId") or (row.get("fixture") or {}).get("id"),
            "source": provider,
        })
    return output


def _merge_absences(by_source: dict[str, dict]) -> dict:
    merged: dict[tuple[str, str], dict] = {}
    queried = []
    for provider, result in by_source.items():
        if not isinstance(result, dict) or result.get("status") not in {"fresh", "cached"}:
            continue
        queried.append(provider)
        rows = result.get("data") if isinstance(result.get("data"), list) else []
        for row_index, item in enumerate(_extract_absences(provider, rows)):
            # Sans club/équipe, un homonyme ne peut pas être rapproché entre fournisseurs.
            team_scope = item["team_key"] or f"unknown:{provider}:{row_index}"
            key = (item["player_key"], team_scope)
            current = merged.get(key)
            if current is None:
                merged[key] = {**item, "sources": [provider], "categories": [item["category"]]}
            else:
                if provider not in current["sources"]:
                    current["sources"].append(provider)
                if item["category"] not in current["categories"]:
                    current["categories"].append(item["category"])
                if item.get("reason") and item["reason"] not in current.get("reasons", []):
                    current.setdefault("reasons", []).append(item["reason"])
    items = list(merged.values())
    for item in items:
        item["cross_source_status"] = "reported_by_multiple_sources" if len(item["sources"]) > 1 else "reported_by_one_source"
        item["category_conflict"] = len([x for x in item["categories"] if x != "unspecified_absence"]) > 1
        item.pop("player_key", None)
        item.pop("team_key", None)
    if items:
        status = "reported"
        message = f"{len(items)} absence(s) signalée(s). Les signalements par plusieurs fournisseurs sont distingués des signalements isolés ; le rapprochement repose sur le nom normalisé et le club."
    elif len(queried) >= 1:
        status = "none_reported"
        message = "Aucune absence n'a été renvoyée par les sources interrogées ; cela ne prouve pas l'absence de blessure ou de suspension."
    else:
        status = "unavailable"
        message = "Les données d'indisponibilité ne sont pas accessibles pour cette rencontre."
    return {"status": status, "queried_sources": queried, "items": items, "message": message}


def enrich_match_data(match: dict, db_path: Path, *, depth: str = "expert") -> dict:
    """Recoupe les sources gratuites disponibles ; toutes les réponses gardent leur provenance."""
    db_path = Path(db_path)
    _ensure(db_path)
    match_id = str(match.get("id") or "")
    kickoff = _iso(match.get("kickoff"))
    now = _utc_now()
    links_before = get_source_links(db_path, match_id)
    kickoff_link = _find_or_link_kickoff_fixture(db_path, match)
    kickoff_id = kickoff_link.get("fixture_id")

    # API-Football peut être directement lié ou provenir de l'identifiant historique de la rencontre.
    api_link = next((x for x in links_before if x["provider"] == "api_football"), None)
    api_fixture_id = api_link.get("external_fixture_id") if api_link else None
    if not api_fixture_id and match_id.startswith("api-football:"):
        api_fixture_id = match_id.split(":", 1)[1]
        register_source_link(db_path, match_id, "api_football", api_fixture_id, method="match_id_prefix")

    result: dict[str, Any] = {
        "status": "partial", "priority": ["kickoffapi_free", "api_football_free", "strikerapi_manual_only"],
        "match_id": match_id,
        "cross_source_linking": {
            "kickoffapi": kickoff_link,
            "api_football": {"status": "linked", "fixture_id": str(api_fixture_id)} if api_fixture_id else {"status": "not_linked", "fixture_id": None},
        },
        "providers": {},
        "lineups_by_source": {},
        "absences_by_source": {},
        "team_statistics": {},
        "player_statistics": {},
    }

    # KickoffAPI gratuit : un lookup calendrier au plus par rencontre (puis lien persistant),
    # compositions à l'approche du coup d'envoi, absences mises en cache quatre heures.
    if kickoffapi_provider.is_configured() and kickoff_id and isinstance(kickoff_link.get("fixture"), dict):
        before_kickoff = (kickoff - now).total_seconds() if kickoff else 0
        lineup_eligible = kickoff is None or -6 * 3600 <= before_kickoff <= 2 * 3600
        fixture_data = kickoff_link["fixture"]
        result["providers"]["kickoffapi"] = {
            "configured": True, "fixture_link": kickoff_link.get("status"),
            "fixture_id": kickoff_id, "fixture_lookup_cache": "shared_date_window",
            "data_source": fixture_data.get("source"),
            "daily_remaining": (kickoff_link.get("lookup_metadata") or {}).get("rate_limit_daily_remaining"),
        }
        if lineup_eligible:
            lineups = _cached_call(db_path, match_id, "kickoffapi", "lineups", 15 * 60,
                lambda: kickoffapi_provider.fetch_lineups(kickoff_id))
            result["lineups_by_source"]["kickoffapi"] = lineups
        else:
            result["lineups_by_source"]["kickoffapi"] = {"status": "not_due", "data": None,
                "error": "Compositions non interrogées plus de deux heures avant ou plus de six heures après le coup d'envoi."}
        home_team_id = ((fixture_data.get("home") or {}).get("id") if isinstance(fixture_data.get("home"), dict) else None)
        away_team_id = ((fixture_data.get("away") or {}).get("id") if isinstance(fixture_data.get("away"), dict) else None)
        absence_rows: list[dict] = []
        absence_results: list[dict] = []
        sidelined_is_relevant = kickoff is None or (kickoff - now).total_seconds() >= -6 * 3600
        for side, team_id in (("home", home_team_id), ("away", away_team_id)) if sidelined_is_relevant else ():
            if not team_id:
                continue
            side_result = _cached_call(db_path, match_id, "kickoffapi", "sidelined", 4 * 3600,
                lambda tid=str(team_id): kickoffapi_provider.fetch_sidelined(tid),
                cache_identity=f"team:{team_id}")
            absence_results.append(side_result)
            if side_result.get("status") in {"fresh", "cached"} and isinstance(side_result.get("data"), list):
                for absence_row in side_result["data"]:
                    if isinstance(absence_row, dict):
                        absence_rows.append({**absence_row, "_matchiq_team_name": match.get(f"{side}_team"),
                                             "_matchiq_team_id": str(team_id), "_matchiq_team_side": side})
        successful_absence_results = [x for x in absence_results if x.get("status") in {"fresh", "cached"}]
        failed_absence_results = [x for x in absence_results if x.get("status") not in {"fresh", "cached"}]
        if successful_absence_results:
            absences = {"status": "fresh" if any(x.get("status") == "fresh" for x in successful_absence_results) else "cached",
                        "data": absence_rows, "metadata": {"team_queries": len(absence_results),
                        "successful_team_queries": len(successful_absence_results), "partial": bool(failed_absence_results),
                        "errors": [x.get("error") for x in failed_absence_results]},
                        "captured_at": max((x.get("captured_at") or "" for x in successful_absence_results)),
                        "cached": all(x.get("cached") for x in successful_absence_results)}
        elif absence_results:
            absences = {"status": "error", "data": None, "error": "; ".join(x.get("error", "erreur") for x in absence_results if x.get("status") == "error")}
        else:
            absences = {"status": "not_applicable_historical" if not sidelined_is_relevant else "unavailable",
                        "data": None, "error": "Pas de requête sidelined pour une rencontre ancienne." if not sidelined_is_relevant else "IDs équipes KickoffAPI introuvables."}
        result["absences_by_source"]["kickoffapi"] = absences
        # Les statistiques détaillées ne sont demandées qu'après le coup d'envoi, jamais sur un match futur.
        if kickoff and kickoff <= now and depth == "maximum":
            result["team_statistics"]["kickoffapi"] = _cached_call(db_path, match_id, "kickoffapi", "team_statistics", 12 * 3600,
                lambda: kickoffapi_provider.fetch_team_statistics(kickoff_id))
            result["player_statistics"]["kickoffapi"] = _cached_call(db_path, match_id, "kickoffapi", "player_statistics", 12 * 3600,
                lambda: kickoffapi_provider.fetch_player_statistics(kickoff_id))
    else:
        result["providers"]["kickoffapi"] = {
            "configured": kickoffapi_provider.is_configured(), "fixture_link": kickoff_link.get("status"),
            "error": kickoff_link.get("error") or ("Clé absente" if not kickoffapi_provider.is_configured() else None),
        }

    # API-Football gratuit : source indépendante de contrôle / secours lorsque l'ID du fournisseur
    # existe. Aucun rapprochement par noms approximatifs n'est utilisé pour ses IDs.
    api_lineups = None
    api_injuries = None
    if api_fixture_id:
        try:
            from backend.app import api_football_provider
            if api_football_provider.is_configured():
                seconds_to_kickoff = (kickoff - now).total_seconds() if kickoff else 0
                if kickoff is None or -6 * 3600 <= seconds_to_kickoff <= 2 * 3600:
                    api_lineups = _cached_call(db_path, match_id, "api_football", "lineups", 15 * 60,
                        lambda: api_football_provider.fetch_fixture_lineups(str(api_fixture_id)))
                else:
                    api_lineups = {"status": "not_due", "data": None,
                        "error": "Compositions non interrogées plus de deux heures avant le coup d'envoi."}
                if kickoff is None or seconds_to_kickoff >= -6 * 3600:
                    api_injuries = _cached_call(db_path, match_id, "api_football", "injuries", 4 * 3600,
                        lambda: api_football_provider.fetch_fixture_injuries(str(api_fixture_id)))
                else:
                    api_injuries = {"status": "not_applicable_historical", "data": None,
                        "error": "Les blessures actuelles ne sont pas utilisées pour expliquer un match ancien."}
                result["providers"]["api_football"] = {"configured": True,
                    "lineups": api_lineups.get("status"), "injuries": api_injuries.get("status")}
                result["lineups_by_source"]["api_football"] = api_lineups
                result["absences_by_source"]["api_football"] = api_injuries
            else:
                result["providers"]["api_football"] = {"configured": False, "error": "Clé API-Football absente."}
        except Exception as exc:
            result["providers"]["api_football"] = {"configured": True, "error": str(exc)[:240]}
    else:
        result["providers"]["api_football"] = {"configured": None, "error": "Aucun identifiant API-Football relié à ce match."}

    result["lineup_consensus"] = _compare_lineups(result["lineups_by_source"])
    result["absences"] = _merge_absences(result["absences_by_source"])
    result["cross_source_linking"]["sources_linked"] = [
        name for name, detail in result["cross_source_linking"].items()
        if isinstance(detail, dict) and detail.get("status") == "linked"
    ]
    result["free_sources_first"] = True
    result["strikerapi_automatic_calls"] = 0
    result["message"] = (
        f"Compositions : {result['lineup_consensus']['status']} · "
        f"Absences : {result['absences']['status']}. "
        "Les identifiants de fixture sont reliés au match local et les divergences restent visibles."
    )
    return result


def format_context_for_report(data: dict) -> str:
    lines = ["", "DONNÉES D'ÉQUIPE — CROISEMENT DES SOURCES GRATUITES"]
    lines.append(data.get("message") or "État des données non disponible.")
    for provider, result in (data.get("lineups_by_source") or {}).items():
        status = result.get("status")
        rows = result.get("data") or []
        lines.append(f"Compositions {provider} : {status} · {len(rows) if isinstance(rows, list) else 0} équipe(s).")
        if isinstance(rows, list):
            for team_row in rows:
                team = (team_row.get("team") or {}).get("name") if isinstance(team_row.get("team"), dict) else team_row.get("team_name")
                formation = team_row.get("formation") or "formation non précisée"
                starting = team_row.get("startXI") or team_row.get("start_xi") or team_row.get("starting_xi") or []
                substitutes = team_row.get("substitutes") or []
                def player_names(entries):
                    names = []
                    for entry in entries if isinstance(entries, list) else []:
                        if not isinstance(entry, dict):
                            continue
                        player = entry.get("player") if isinstance(entry.get("player"), dict) else entry
                        name = str(player.get("name") or player.get("player_name") or "").strip()
                        if name:
                            names.append(name)
                    return names
                xi_names, sub_names = player_names(starting), player_names(substitutes)
                lines.append(f"- {team or 'Équipe non précisée'} · {formation} · titulaires ({len(xi_names)}) : {', '.join(xi_names) if xi_names else 'non publiés'} · remplaçants ({len(sub_names)}) : {', '.join(sub_names) if sub_names else 'non publiés'}.")
        elif result.get("error"):
            lines.append(f"- Erreur source : {result.get('error')}")
    consensus = data.get("lineup_consensus") or {}
    lines.append(f"Recoupement compositions : {consensus.get('status')} — {consensus.get('message')}")
    absences = data.get("absences") or {}
    lines.append(f"Blessures/suspensions : {absences.get('status')} — {absences.get('message')}")
    for item in absences.get("items") or []:
        sources = ", ".join(item.get("sources") or [])
        team = f" ({item.get('team')})" if item.get("team") else ""
        lines.append(f"- {item.get('player')}{team} : {item.get('category')} / {item.get('reason')} · sources : {sources} · {item.get('cross_source_status')}.")
    lines.append("Règle MatchIQ : une absence de réponse n'est jamais interprétée comme la preuve qu'un joueur est disponible. En cas de divergence de compositions, les listes source restent séparées.")
    return "\n".join(lines)
