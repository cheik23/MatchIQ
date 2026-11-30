"""Shared match identity, source provenance and fixture enrichment.

This module performs no network or database I/O.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo
from typing import Any, Iterable

PARIS = ZoneInfo("Europe/Paris")

# Higher values win for upcoming fixture metadata.
FIXTURE_SOURCE_PRIORITY = {
    "api_football": 6,
    "football_data_org": 5,
    "espn": 4,
    "openligadb": 3,
    "openfootball": 2,
    "openfootball_europe": 2,
    "football_data_co_uk": 1,
}

# Preserve the current historical preference order from prediction_engine.
# This is intentionally a separate policy from fixture priority.
HISTORY_SOURCE_PRIORITY = {
    "openfootball": 6,
    "openfootball_europe": 6,
    "football_data_org": 5,
    "football_data_co_uk": 4,
    "api_football": 1,
    "espn": 1,
    "openligadb": 1,
}

ALIASES = {
    "man utd": "manchester united",
    "man united": "manchester united",
    "manchester utd": "manchester united",
    "man city": "manchester city",
    "ath madrid": "atletico madrid",
    "atletico de madrid": "atletico madrid",
    "internazionale": "inter milan",
    "inter": "inter milan",
    "paris saint germain": "psg",
    "paris sg": "psg",
    "bayern munich": "bayern munich",
    "bayern munchen": "bayern munich",
    "sporting lisbon": "sporting cp",
    "spurs": "tottenham",
    "olympique lyonnais": "lyon",
    "ol": "lyon",
    "olympique de marseille": "marseille",
    "om": "marseille",
    "as saint etienne": "saint etienne",
    "st etienne": "saint etienne",
    "asse": "saint etienne",
    "saint etienne": "saint etienne",
    "stade brestois 29": "brest",
    "clermont foot 63": "clermont",
    "ogc nice": "nice",
    "rc lens": "lens",
    "as monaco": "monaco",
    "stade rennais": "rennes",
    "stade de reims": "reims",
    "aj auxerre": "auxerre",
    "ac ajaccio": "ajaccio",
    "paris saint germain fc": "psg",
    "racing club de strasbourg alsace": "strasbourg",
}


# COMPETITION_TEAM_ALIASES_V1
# Alias strictement limités à une famille de compétition.
# Aucune fusion par similarité approximative n'est effectuée.
COMPETITION_TEAM_ALIASES = {
    "portugal primeira liga": {
        "c d nacional": "nacional",
        "cd nacional": "nacional",
        "cs maritimo": "maritimo",
        "cd santa clara": "santa clara",
    },
    "germany bundesliga": {
        "hamburg sv": "hamburger sv",
        "hamburger sv": "hamburger sv",
        "sv werder bremen": "werder bremen",
        "sv elversberg": "elversberg",
        "sv 07 elversberg": "elversberg",
    },
    "netherlands eredivisie": {
        "sbv excelsior": "excelsior",
        "twente 65": "twente",
        "telstar 1963": "telstar",
        "willem ii tilburg": "willem ii",
    },
    "italy serie a": {
        "us lecce": "lecce",
        "ssc napoli": "napoli",
        "frosinone calcio": "frosinone",
        "cagliari calcio": "cagliari",
        "ss lazio": "lazio",
        "genoa cfc": "genoa",
        "udinese calcio": "udinese",
    },
    "france ligue 1": {
        "es troyes": "troyes",
    },
}


def _plain(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.casefold().strip()


def normalize_source(value: object) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", _plain(value)).strip()
    # StrikerAPI has appeared with and without a separating space in adapters.
    if text in {"strikerapi", "striker api"}:
        return "strikerapi"
    if "api football" in text or text == "apisports":
        return "api_football"
    if "football data org" in text:
        return "football_data_org"
    if "football data co uk" in text:
        return "football_data_co_uk"
    if "openfootball europe" in text:
        return "openfootball_europe"
    if "openfootball" in text:
        return "openfootball"
    if "openliga" in text:
        return "openligadb"
    if "espn" in text:
        return "espn"
    return text.replace(" ", "_") or "unknown"


def source_priority(source: object, *, domain: str = "fixture") -> int:
    mapping = (
        HISTORY_SOURCE_PRIORITY if domain == "history"
        else FIXTURE_SOURCE_PRIORITY
    )
    return mapping.get(normalize_source(source), 0)


def competition_family(value: object) -> str:
    # Lazy import avoids an import cycle with the prediction engine.
    from .prediction_engine import _competition_family
    return str(_competition_family(value) or "")


def normalize_team(value: object, competition: object = None) -> str:
    raw = re.sub(r"[^a-z0-9]+", " ", _plain(value)).strip()
    if not raw:
        return ""

    normalized = ALIASES.get(raw, raw)
    normalized = re.sub(
        r"\b(fc|cf|sc|afc|ac|the|club|football|futbol|de|of)\b",
        " ",
        normalized,
    )
    normalized = " ".join(normalized.split())
    normalized = ALIASES.get(normalized, normalized)

    # Reuse competition-specific aliases already audited by MatchIQ.
    if competition:
        from .historical_quality_audit import canonical_team
        family = competition_family(competition)
        normalized = canonical_team(normalized, family)

        # Exact aliases for provider naming variants observed during
        # real ESPN/OpenFootball reconciliation. These do not modify
        # historical normalization or apply across unrelated leagues.
        normalized = COMPETITION_TEAM_ALIASES.get(
            family, {}
        ).get(normalized, normalized)

    return " ".join(str(normalized or "").split())


def parse_datetime(value: object) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _is_date_only(value: object) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value or "").strip()))


def _match_day(value: object) -> date | None:
    raw = str(value or "").strip()
    if _is_date_only(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    parsed = parse_datetime(raw)
    return parsed.astimezone(PARIS).date() if parsed else None


def match_identity(row: dict) -> tuple[str, str, str] | None:
    if not isinstance(row, dict):
        return None
    family = competition_family(row.get("competition"))
    home = normalize_team(row.get("home_team"), row.get("competition"))
    away = normalize_team(row.get("away_team"), row.get("competition"))
    if not family or not home or not away or home == away:
        return None
    return family, home, away


def same_fixture(
    left: dict,
    right: dict,
    *,
    max_hours: float = 8.0,
) -> bool:
    left_identity = match_identity(left)
    right_identity = match_identity(right)
    if not left_identity or left_identity != right_identity:
        return False

    left_raw = left.get("kickoff")
    right_raw = right.get("kickoff")
    left_day = _match_day(left_raw)
    right_day = _match_day(right_raw)
    if not left_day or left_day != right_day:
        return False

    # A date without an hour can only establish same-day identity.
    if _is_date_only(left_raw) or _is_date_only(right_raw):
        return True

    left_dt = parse_datetime(left_raw)
    right_dt = parse_datetime(right_raw)
    if not left_dt or not right_dt:
        return False
    try:
        return abs((left_dt - right_dt).total_seconds()) <= max_hours * 3600
    except (TypeError, OverflowError):
        return False


def same_historical_match(left: dict, right: dict) -> bool:
    if not same_fixture(left, right, max_hours=36.0):
        return False
    try:
        return (
            int(left.get("home_score")) == int(right.get("home_score"))
            and int(left.get("away_score")) == int(right.get("away_score"))
            and left.get("home_score") is not None
            and left.get("away_score") is not None
            and right.get("home_score") is not None
            and right.get("away_score") is not None
        )
    except (TypeError, ValueError, OverflowError):
        return False



def extract_source_identifier(row: dict) -> dict | None:
    """Extract a provider ID without confusing it with MatchIQ's local ID.

    `provider_id` means an identifier issued by the upstream provider.
    `provider_stable_key` means a deterministic key generated by a feed
    adapter because the upstream feed has no explicit match ID.
    """
    if not isinstance(row, dict):
        return None

    source_label = str(row.get("data_source") or "").strip()
    source = normalize_source(source_label)
    raw_id = str(row.get("id") or "").strip()

    external = row.get("external_id")
    if external is not None and str(external).strip():
        return {
            "source": source,
            "source_label": source_label or source,
            "external_id": str(external).strip(),
            "identifier_kind": "provider_id",
            "source_scope": str(row.get("competition_code") or "").strip() or None,
        }

    # Historical imports often prefix local identifiers with "history:".
    identifier = raw_id
    if identifier.startswith("history:"):
        identifier = identifier[len("history:"):]

    if source == "api_football":
        match = re.fullmatch(r"api-football:(\d+)", identifier)
        if match:
            value = match.group(1)
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": value,
                "identifier_kind": "provider_id",
                "source_scope": None,
            }

    elif source == "espn":
        match = re.fullmatch(r"espn-(.+)-(\d+)", identifier)
        if match:
            competition_code, event_id = match.groups()
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": f"{competition_code}:{event_id}",
                "identifier_kind": "provider_id",
                "source_scope": competition_code,
            }

    elif source == "football_data_org":
        match = re.fullmatch(r"football-data-org:(\d+)", identifier)
        if match:
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": match.group(1),
                "identifier_kind": "provider_id",
                "source_scope": None,
            }

    elif source == "openligadb":
        match = re.search(r"openligadb-(\d+)$", identifier)
        if match:
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": match.group(1),
                "identifier_kind": "provider_id",
                "source_scope": None,
            }

    elif source in {"openfootball", "openfootball_europe"}:
        match = re.fullmatch(r"[^:]+:(.+)", raw_id)
        if match:
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": match.group(1),
                "identifier_kind": "provider_stable_key",
                "source_scope": None,
            }

    elif source == "football_data_co_uk":
        if identifier and identifier != raw_id or identifier.startswith("football-data-"):
            return {
                "source": source,
                "source_label": source_label or source,
                "external_id": identifier,
                "identifier_kind": "provider_stable_key",
                "source_scope": None,
            }

    return None

def _missing(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _same_value(left: Any, right: Any) -> bool:
    try:
        return left == right
    except Exception:
        return False


def _is_unconfirmed_football_data_uk_noon(
    source: object,
    value: Any,
) -> bool:
    """Recognize the observed noon-UTC placeholder in historical UK data."""
    if normalize_source(source) != "football_data_co_uk":
        return False
    parsed = parse_datetime(value)
    return bool(
        parsed
        and parsed.hour == 12
        and parsed.minute == 0
        and parsed.second == 0
        and parsed.microsecond == 0
        and parsed.utcoffset() == timedelta(0)
    )


def _critical_values_equivalent(
    field: str,
    left: Any,
    right: Any,
    competition: object = None,
    *,
    left_source: object = None,
    right_source: object = None,
    entity_type: str | None = None,
) -> bool:
    """Compare critical fields using MatchIQ's canonical semantics."""
    if field in {"home_team", "away_team"}:
        left_team = normalize_team(left, competition)
        right_team = normalize_team(right, competition)
        return bool(left_team and left_team == right_team)

    if field == "competition":
        left_family = competition_family(left)
        right_family = competition_family(right)
        if left_family and right_family:
            return left_family == right_family
        return _plain(left) == _plain(right)

    if field == "kickoff":
        left_day = _match_day(left)
        right_day = _match_day(right)
        if not left_day or left_day != right_day:
            return False

        # In historical data only, football-data.co.uk's exact noon-UTC
        # timestamp is treated as an unconfirmed hour. The original value
        # remains preserved in the source observations.
        if entity_type == "history":
            left_placeholder = _is_unconfirmed_football_data_uk_noon(
                left_source, left
            )
            right_placeholder = _is_unconfirmed_football_data_uk_noon(
                right_source, right
            )
            if left_placeholder != right_placeholder:
                return True

        # A date without an hour contains less precision than a timestamp.
        if _is_date_only(left) or _is_date_only(right):
            return True

        left_dt = parse_datetime(left)
        right_dt = parse_datetime(right)
        return bool(left_dt and right_dt and left_dt == right_dt)

    if field in {"home_score", "away_score"}:
        try:
            return (
                left is not None
                and right is not None
                and int(left) == int(right)
            )
        except (TypeError, ValueError, OverflowError):
            return _same_value(left, right)

    if field == "fixture_status":
        return str(left or "").strip().casefold() == str(right or "").strip().casefold()

    return _same_value(left, right)


_CRITICAL_FIELDS = {
    "competition", "home_team", "away_team", "kickoff",
    "home_score", "away_score", "fixture_status",
}


def merge_match_observations(
    observations: Iterable[dict],
    *,
    priorities: dict[str, int] | None = None,
    entity_type: str | None = None,
) -> dict:
    """Merge complementary observations and retain provenance/conflicts.

    Higher-priority observations win individual field conflicts. Conflicts
    remain explicitly recorded in `source_conflicts`; no observation is lost
    from the provenance summary.
    """
    rows = [dict(row) for row in observations if isinstance(row, dict)]
    if not rows:
        raise ValueError("Au moins une observation de match est nécessaire.")

    priority_map = priorities or FIXTURE_SOURCE_PRIORITY
    ranked = sorted(
        enumerate(rows),
        key=lambda pair: (
            -priority_map.get(normalize_source(pair[1].get("data_source")), 0),
            pair[0],
        ),
    )

    primary = ranked[0][1]
    primary_source = normalize_source(primary.get("data_source"))
    merged: dict[str, Any] = {}
    field_sources: dict[str, str] = {}
    source_ids: dict[str, str] = {}
    sources: list[str] = []
    conflicts: dict[str, list[dict[str, Any]]] = {}

    for _, row in ranked:
        source = normalize_source(row.get("data_source"))
        display_source = str(row.get("data_source") or "unknown")
        if display_source not in sources:
            sources.append(display_source)

        external_id = row.get("id")
        if external_id is not None and str(external_id).strip():
            source_ids[source] = str(external_id)

        for field, value in row.items():
            if field in {"id", "data_source", "updated_at"} or _missing(value):
                continue

            if field not in merged:
                merged[field] = value
                field_sources[field] = display_source
                continue

            existing = merged[field]
            if _same_value(existing, value):
                continue

            if field in _CRITICAL_FIELDS and not _critical_values_equivalent(
                field,
                existing,
                value,
                primary.get("competition") or row.get("competition"),
                left_source=field_sources.get(field),
                right_source=display_source,
                entity_type=entity_type,
            ):
                entries = conflicts.setdefault(field, [])
                for item in (
                    {"source": field_sources.get(field, "unknown"), "value": existing},
                    {"source": display_source, "value": value},
                ):
                    if not any(
                        entry["source"] == item["source"]
                        and _same_value(entry["value"], item["value"])
                        for entry in entries
                    ):
                        entries.append(item)

    merged["id"] = primary.get("id")
    merged["data_source"] = primary.get("data_source") or primary_source
    merged["data_sources"] = sources
    merged["source_ids"] = source_ids
    merged["field_sources"] = field_sources
    merged["source_conflicts"] = [
        {"field": field, "observations": entries}
        for field, entries in sorted(conflicts.items())
    ]

    timestamps = [
        parse_datetime(row.get("updated_at"))
        for row in rows
        if row.get("updated_at")
    ]
    timestamps = [value for value in timestamps if value is not None]
    if timestamps:
        merged["updated_at"] = max(timestamps).isoformat()
    elif primary.get("updated_at") is not None:
        merged["updated_at"] = primary["updated_at"]

    return merged


def dedupe_upcoming_matches(
    rows: list[dict],
) -> tuple[list[dict], int]:
    """Deduplicate fixtures and merge the observations of each fixture.

    Deux observations ne peuvent être le même match que si leur identité
    normalisée (famille de compétition, équipe domicile, équipe extérieur) est
    identique : les candidats sont donc indexés par cette identité. La
    comparaison reste la même (`same_fixture`), mais elle n'est plus faite
    contre toutes les lignes déjà conservées, ce qui rendait le coût
    quadratique sur les calendriers complets (183 s pour 3 004 rencontres).
    """
    end_of_time = datetime.max.replace(tzinfo=timezone.utc)

    def sort_key(row):
        raw = row.get("kickoff")
        if _is_date_only(raw):
            try:
                parsed = datetime.combine(
                    date.fromisoformat(str(raw)), time.min, tzinfo=timezone.utc
                )
            except ValueError:
                parsed = end_of_time
        else:
            parsed = parse_datetime(raw) or end_of_time
        return (
            parsed,
            -source_priority(row.get("data_source"), domain="fixture"),
        )

    kept: list[dict] = []
    duplicates = 0
    buckets: dict[tuple[str, str, str], list[int]] = {}

    for original in sorted(rows, key=sort_key):
        row = dict(original)
        identity = match_identity(row)
        duplicate_index = None
        if identity is not None:
            for index in buckets.get(identity, ()):
                if same_fixture(row, kept[index]):
                    duplicate_index = index
                    break
        if duplicate_index is None:
            kept.append(row)
            if identity is not None:
                buckets.setdefault(identity, []).append(len(kept) - 1)
            continue

        duplicates += 1
        merged = merge_match_observations([kept[duplicate_index], row])
        kept[duplicate_index] = merged
        merged_identity = match_identity(merged)
        if merged_identity != identity:
            if identity is not None:
                bucket = buckets.get(identity) or []
                if duplicate_index in bucket:
                    bucket.remove(duplicate_index)
            if merged_identity is not None:
                buckets.setdefault(merged_identity, []).append(duplicate_index)

    return kept, duplicates


def historical_source_priority(source: object) -> int:
    return source_priority(source, domain="history")
