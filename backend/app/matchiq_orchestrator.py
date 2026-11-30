"""MatchIQ multi-source collection coordinator.

This first version collects provider observations only.
It deliberately performs no SQLite writes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo


PARIS = ZoneInfo("Europe/Paris")

SOURCE_NAMES = (
    "api_football",
    "espn",
    "openfootball",
    "football_data_org",
    "openligadb",
)


@dataclass(frozen=True)
class SourceAdapter:
    name: str
    fetch: Callable[[], Any] | None
    items_key: str = "items"
    skip_reason: str | None = None


def _parse_local_day(value: Any) -> date | None:
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(PARIS).date()
    except (TypeError, ValueError, OverflowError):
        return None


def _provider_result(
    name: str,
    payload: Any,
    items_key: str,
) -> dict:
    if isinstance(payload, list):
        items = payload
        failures = []
        metadata = {}
        provider_label = name
        upstream_status = None
        note = None

    elif isinstance(payload, dict):
        raw_items = payload.get(items_key, [])
        if raw_items is None:
            raw_items = []
        if not isinstance(raw_items, list):
            raise TypeError(
                f"{name}: le champ {items_key!r} n'est pas une liste."
            )

        items = raw_items
        raw_failures = payload.get("failures") or []
        if isinstance(raw_failures, (str, bytes)):
            raw_failures = [str(raw_failures)]
        failures = [str(value) for value in raw_failures]

        metadata = {
            key: value
            for key, value in payload.items()
            if key not in {
                items_key, "items", "matches", "failures",
                "source", "status", "note",
            }
            and isinstance(value, (str, int, float, bool, type(None)))
        }
        provider_label = str(payload.get("source") or name)
        upstream_status = payload.get("status")
        note = payload.get("note")

    else:
        raise TypeError(
            f"{name}: format de retour inattendu "
            f"({type(payload).__name__})."
        )

    clean_items = []
    invalid_items = 0

    for item in items:
        if not isinstance(item, dict):
            invalid_items += 1
            continue

        row = dict(item)
        row.setdefault("data_source", name)
        clean_items.append(row)

    if invalid_items:
        failures.append(
            f"{invalid_items} élément(s) ignoré(s) : format de match invalide."
        )

    if upstream_status == "error":
        status = "error"
    elif failures and clean_items:
        status = "partial"
    elif failures:
        status = "error"
    elif clean_items:
        status = "success"
    else:
        status = "no_data"

    return {
        "source": name,
        "source_label": provider_label,
        "status": status,
        "records_found": len(clean_items),
        "items": clean_items,
        "failures": failures,
        "note": note,
        "metrics": metadata,
    }


def collect_from_adapters(
    adapters: list[SourceAdapter],
    *,
    window_start: date,
    window_end: date,
) -> dict:
    """Execute each enabled adapter independently.

    Exceptions from one provider never stop the other providers.
    No persistence or retry is performed.
    """
    if window_end < window_start:
        raise ValueError('window_end doit être postérieure ou égale à window_start.')
    names = [adapter.name for adapter in adapters]
    if len(names) != len(set(names)):
        raise ValueError('Un fournisseur ne peut apparaître qu’une fois par collecte.')

    sources: dict[str, dict] = {}
    combined_items: list[dict] = []

    for adapter in adapters:
        if adapter.skip_reason:
            sources[adapter.name] = {
                "source": adapter.name,
                "status": "skipped",
                "records_found": 0,
                "items": [],
                "failures": [],
                "note": adapter.skip_reason,
                "metrics": {},
            }
            continue

        if adapter.fetch is None:
            sources[adapter.name] = {
                "source": adapter.name,
                "status": "skipped",
                "records_found": 0,
                "items": [],
                "failures": [],
                "note": "Aucune fonction de collecte disponible.",
                "metrics": {},
            }
            continue

        try:
            payload = adapter.fetch()
            result = _provider_result(
                adapter.name,
                payload,
                adapter.items_key,
            )
        except Exception as exc:
            result = {
                "source": adapter.name,
                "status": "error",
                "records_found": 0,
                "items": [],
                "failures": [
                    f"{type(exc).__name__}: {str(exc)[:500]}"
                ],
                "note": "Échec isolé : les autres fournisseurs continuent.",
                "metrics": {},
            }

        sources[adapter.name] = result
        combined_items.extend(result["items"])

    statuses = [item["status"] for item in sources.values()]
    has_data = bool(combined_items)
    has_failures = any(
        status in {"error", "partial"} for status in statuses
    )

    if has_data and has_failures:
        overall_status = "partial"
    elif has_data:
        overall_status = "ok"
    elif has_failures:
        overall_status = "error"
    else:
        overall_status = "no_data"

    return {
        "status": overall_status,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "sources_requested": len(adapters),
        "sources_with_data": sum(
            status in {"success", "partial"}
            for status in statuses
        ),
        "sources_failed": sum(
            status == "error" for status in statuses
        ),
        "sources_skipped": sum(
            status == "skipped" for status in statuses
        ),
        "records_collected": len(combined_items),
        "items": combined_items,
        "sources": sources,
        "persisted": False,
        "note": (
            "Collecte uniquement : aucune écriture SQLite, "
            "aucune fusion destructive et aucune relance automatique."
        ),
    }


def _openligadb_adapter(
    shortcuts: list[str],
    *,
    today: date,
    last_day: date,
) -> SourceAdapter:
    if not shortcuts:
        return SourceAdapter(
            name="openligadb",
            fetch=None,
            skip_reason=(
                "Compétitions OpenLigaDB non sélectionnées. "
                "Fournir explicitement les league_shortcuts."
            ),
        )

    cleaned = list(dict.fromkeys(
        str(value).strip().lower() for value in shortcuts if str(value).strip()
    ))

    if not cleaned:
        return SourceAdapter(
            name="openligadb",
            fetch=None,
            skip_reason="Aucune compétition OpenLigaDB valide sélectionnée.",
        )

    if len(cleaned) > 12:
        raise ValueError(
            "OpenLigaDB : 12 compétitions maximum par exécution."
        )

    def fetch():
        import time
        from backend.app.providers import (
            fetch_openligadb_available_leagues,
            fetch_openligadb_season_matches,
        )

        catalog = fetch_openligadb_available_leagues(today.year)
        by_shortcut = {}

        for league in catalog:
            shortcut = str(
                league.get("league_shortcut") or ""
            ).strip().lower()
            if shortcut:
                by_shortcut.setdefault(shortcut, []).append(league)

        rows = []
        failures = []
        processed = 0
        attempted = 0
        not_found = []

        for shortcut in cleaned:
            leagues = by_shortcut.get(shortcut, [])
            if not leagues:
                not_found.append(shortcut)
                continue

            for league in leagues:
                if attempted:
                    time.sleep(1.05)
                attempted += 1

                season = int(league.get("season") or today.year)

                try:
                    fixtures = fetch_openligadb_season_matches(
                        shortcut, season
                    )
                    processed += 1

                    for fixture in fixtures:
                        row = dict(fixture)
                        match_day = _parse_local_day(row.get("kickoff"))

                        if not match_day or not (
                            today <= match_day <= last_day
                        ):
                            continue

                        row["data_source"] = "openligadb"
                        row.setdefault(
                            "competition",
                            league.get("league_name") or shortcut,
                        )
                        row.setdefault("home_score", None)
                        row.setdefault("away_score", None)
                        rows.append(row)

                except Exception as exc:
                    failures.append(
                        f"{shortcut}/{season}: "
                        f"{type(exc).__name__}: {str(exc)[:300]}"
                    )

        for shortcut in not_found:
            failures.append(
                f"{shortcut}: compétition absente du catalogue "
                f"OpenLigaDB pour {today.year}."
            )

        return {
            "source": "OpenLigaDB",
            "items": rows,
            "failures": failures,
            "catalog_competitions": len(catalog),
            "competitions_selected": len(cleaned),
            "competitions_attempted": attempted,
            "competitions_processed": processed,
        }

    return SourceAdapter(name="openligadb", fetch=fetch)


def build_default_adapters(
    *,
    days_ahead: int,
    today: date,
    selected_sources: set[str] | None = None,
    openligadb_shortcuts: list[str] | None = None,
) -> list[SourceAdapter]:
    if not 1 <= days_ahead <= 30:
        raise ValueError("days_ahead doit être compris entre 1 et 30.")

    selected = set(
        SOURCE_NAMES if selected_sources is None else selected_sources
    )
    unknown = selected - set(SOURCE_NAMES)
    if unknown:
        raise ValueError(
            "Sources inconnues : " + ", ".join(sorted(unknown))
        )

    last_day = today + timedelta(days=days_ahead - 1)
    adapters: list[SourceAdapter] = []

    # Les sources publiques sont exécutées indépendamment.
    if "espn" in selected:
        adapters.append(SourceAdapter(
            name="espn",
            fetch=lambda: __import__(
                "backend.app.espn_provider",
                fromlist=["fetch_espn_fixtures"],
            ).fetch_espn_fixtures(days_ahead=days_ahead),
        ))

    if "openfootball" in selected:
        adapters.append(SourceAdapter(
            name="openfootball",
            fetch=lambda: __import__(
                "backend.app.openfootball_provider",
                fromlist=["fetch_openfootball_fixtures"],
            ).fetch_openfootball_fixtures(days_ahead=days_ahead),
        ))

    if "football_data_org" in selected:
        def fetch_football_data_org():
            from backend.app.football_data_org_provider import (
                fetch_matches,
                is_configured,
                FootballDataOrgConfigurationError,
            )
            if not is_configured():
                raise FootballDataOrgConfigurationError(
                    "Fournisseur non configuré."
                )
            return fetch_matches(today, last_day)

        adapters.append(SourceAdapter(
            name="football_data_org",
            fetch=fetch_football_data_org,
            items_key="matches",
        ))

    if "openligadb" in selected:
        adapters.append(_openligadb_adapter(
            openligadb_shortcuts or [],
            today=today,
            last_day=last_day,
        ))

    # API-Football est exécutée après les sources publiques.
    # Son quota et son cache internes restent entièrement propriétaires
    # du module fournisseur existant.
    if "api_football" in selected:
        def fetch_api_football():
            from backend.app.api_football_provider import (
                fetch_api_football_fixtures,
                is_configured,
                ApiFootballConfigurationError,
            )
            if not is_configured():
                raise ApiFootballConfigurationError(
                    "Fournisseur non configuré."
                )
            return fetch_api_football_fixtures(days_ahead=days_ahead)

        adapters.append(SourceAdapter(
            name="api_football",
            fetch=fetch_api_football,
        ))

    return adapters


def collect_upcoming(
    *,
    days_ahead: int = 30,
    selected_sources: set[str] | None = None,
    openligadb_shortcuts: list[str] | None = None,
) -> dict:
    """Collect upcoming fixtures from selected providers.

    WARNING: this function performs real provider requests.
    It does not write to SQLite, but provider quotas may be consumed.
    """
    today = datetime.now(PARIS).date()
    last_day = today + timedelta(days=days_ahead - 1)

    adapters = build_default_adapters(
        days_ahead=days_ahead,
        today=today,
        selected_sources=selected_sources,
        openligadb_shortcuts=openligadb_shortcuts,
    )

    return collect_from_adapters(
        adapters,
        window_start=today,
        window_end=last_day,
    )
