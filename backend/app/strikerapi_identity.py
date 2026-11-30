"""Safe persistence and lookup of verified StrikerAPI fixture identifiers.

This module stores only the provider-issued game_id in matchiq_match_sources.
It deliberately does not create matchiq_match_observations: local competition or
other fields are not re-labelled as StrikerAPI observations.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.match_identity import (
    normalize_source,
    normalize_team,
    parse_datetime,
    same_fixture,
)


class StrikerAPIIdentityError(RuntimeError):
    """A StrikerAPI identifier cannot safely be attached or reused."""


# The currently documented list_games default is the English Premier League.
# The public parameter list does not document a league filter, so persistent
# cross-competition links are deliberately disabled until that contract is
# confirmed against the provider. Existing per-league lookup behavior is kept.
_PERSISTENT_SCOPE = "english_premier_league_default"


def _scope_for_match(match: dict) -> str:
    from backend.app.strikerapi_automation import (
        is_english_premier_competition,
        league_for_competition,
    )

    league = league_for_competition(match.get("competition"))
    if league:
        return str(league)
    if is_english_premier_competition(match.get("competition")):
        return "english_premier_league_default"
    raise StrikerAPIIdentityError(
        "Compétition non couverte : aucune correspondance StrikerAPI ne peut être réutilisée."
    )


def _load_state(db_path: str | Path) -> tuple[Path, dict]:
    from backend.app.matchiq_persistence import (
        _database_state,
        _readonly_connection,
        _required_tables,
    )

    path = Path(db_path).resolve()
    conn = _readonly_connection(path)
    try:
        _required_tables(conn)
        state = _database_state(conn)
    finally:
        conn.close()
    return path, state


def _local_master(state: dict, match: dict) -> dict:
    match_id = str(match.get("id") or "").strip()
    if not match_id:
        raise StrikerAPIIdentityError(
            "Identifiant local MatchIQ absent : lien StrikerAPI non enregistré."
        )
    master = next(
        (row for row in state["matches"] if str(row.get("id")) == match_id),
        None,
    )
    if master is None:
        raise StrikerAPIIdentityError(
            f"Match maître MatchIQ introuvable : {match_id}."
        )
    if not same_fixture(match, master):
        raise StrikerAPIIdentityError(
            "Les informations du match sélectionné ne correspondent plus au match maître SQLite."
        )
    return master


def _provider_fixture_matches(match: dict, source_game: dict) -> bool:
    if not isinstance(source_game, dict):
        return False
    home = source_game.get("home") or {}
    away = source_game.get("away") or {}
    if not isinstance(home, dict) or not isinstance(away, dict):
        return False

    local_home = normalize_team(match.get("home_team"), match.get("competition"))
    local_away = normalize_team(match.get("away_team"), match.get("competition"))
    source_home = normalize_team(home.get("name"), match.get("competition"))
    source_away = normalize_team(away.get("name"), match.get("competition"))
    if not local_home or not local_away or (local_home, local_away) != (source_home, source_away):
        return False

    local_kickoff = parse_datetime(match.get("kickoff"))
    source_kickoff = parse_datetime(
        source_game.get("starts_at") or source_game.get("date")
    )
    if not local_kickoff or not source_kickoff:
        return False
    return abs((local_kickoff - source_kickoff).total_seconds()) <= 4 * 3600


def find_registered_game_id(
    db_path: str | Path,
    match: dict,
    *,
    source_scope: str,
) -> str | None:
    """Return a previously verified ID, or None when no link exists.

    A stale or contradictory link is an error, not a reason to silently fall
    back to an unverified identifier.
    """
    expected_scope = _scope_for_match(match)
    if str(source_scope or "") != expected_scope:
        raise StrikerAPIIdentityError(
            "Le périmètre StrikerAPI demandé ne correspond pas à la compétition du match."
        )
    # Do not trust an undocumented competition filter for durable ID reuse.
    if expected_scope != _PERSISTENT_SCOPE:
        return None

    _path, state = _load_state(db_path)
    master = _local_master(state, match)
    match_id = str(master["id"])
    links = [
        row for row in state["links"]
        if str(row.get("match_id") or "") == match_id
        and normalize_source(row.get("source")) == "strikerapi"
    ]
    if not links:
        return None
    if len(links) != 1:
        raise StrikerAPIIdentityError(
            "Plusieurs identifiants StrikerAPI sont associés au même match. Réconciliation manuelle nécessaire."
        )

    link = links[0]
    external_id = str(link.get("external_id") or "").strip()
    if (
        not external_id
        or link.get("identifier_kind") != "provider_id"
        or str(link.get("source_scope") or "") != expected_scope
    ):
        raise StrikerAPIIdentityError(
            "La correspondance StrikerAPI enregistrée est incomplète ou liée à un autre périmètre de compétition."
        )
    return external_id


def register_verified_game_id(
    db_path: str | Path,
    match: dict,
    source_game: dict,
    *,
    source_scope: str,
) -> dict | None:
    """Persist a provider ID after strict fixture verification.

    Persistence goes through MatchIQ's existing transactional plan applier,
    which creates and verifies a SQLite backup before any write.
    """
    expected_scope = _scope_for_match(match)
    if str(source_scope or "") != expected_scope:
        raise StrikerAPIIdentityError(
            "Le périmètre StrikerAPI ne correspond pas à la compétition sélectionnée."
        )
    # Keep current behavior for other leagues, but do not persist a durable
    # association until the provider documents a reliable league filter.
    if expected_scope != _PERSISTENT_SCOPE:
        return None

    game_id = str((source_game or {}).get("game_id") or "").strip()
    if not game_id:
        raise StrikerAPIIdentityError(
            "La réponse StrikerAPI ne contient pas de game_id exploitable."
        )
    if not _provider_fixture_matches(match, source_game):
        raise StrikerAPIIdentityError(
            "Les équipes ou le coup d'envoi du match StrikerAPI ne correspondent pas au match MatchIQ."
        )

    path, state = _load_state(db_path)
    master = _local_master(state, match)
    match_id = str(master["id"])

    same_match_links = [
        row for row in state["links"]
        if str(row.get("match_id") or "") == match_id
        and normalize_source(row.get("source")) == "strikerapi"
    ]
    if same_match_links:
        if len(same_match_links) == 1:
            old = same_match_links[0]
            if (
                str(old.get("external_id") or "") == game_id
                and str(old.get("source_scope") or "") == expected_scope
                and old.get("identifier_kind") == "provider_id"
            ):
                return {
                    "status": "already_registered",
                    "match_id": match_id,
                    "game_id": game_id,
                    "source_scope": expected_scope,
                }
        raise StrikerAPIIdentityError(
            "Un autre identifiant StrikerAPI est déjà associé à ce match. Aucun remplacement automatique."
        )

    collision = next(
        (
            row for row in state["links"]
            if normalize_source(row.get("source")) == "strikerapi"
            and str(row.get("external_id") or "") == game_id
            and str(row.get("match_id") or "") != match_id
        ),
        None,
    )
    if collision is not None:
        raise StrikerAPIIdentityError(
            "Cet identifiant StrikerAPI est déjà lié à un autre match MatchIQ."
        )

    from backend.app.matchiq_persistence import apply_reconciliation_plan
    from backend.app.matchiq_reconciliation import reconciliation_state_fingerprint

    now = datetime.now(timezone.utc).isoformat()
    link = {
        "entity_type": "fixture",
        "match_id": match_id,
        "source": "strikerapi",
        "source_label": "StrikerAPI",
        "external_id": game_id,
        "source_scope": expected_scope,
        "identifier_kind": "provider_id",
        "registered_at": now,
        "last_seen_at": now,
        "record_updated_at": None,
    }
    fingerprint = reconciliation_state_fingerprint(
        state["matches"], state["links"], state["observations"],
        state["conflicts"], entity_type="fixture",
    )
    plan = {
        "entity_type": "fixture",
        "state_fingerprint": fingerprint,
        "persisted": False,
        "groups": [{
            "action": "enrich_existing",
            "match_id": match_id,
            "merged": {**master, "id": match_id},
            "candidate_updates": {},
            "source_links_to_register": [link],
            "source_links_to_update": [],
            "observations_to_record": [],
            "source_conflicts": [],
            "existing_open_conflicts_to_preserve": [
                row for row in state["conflicts"]
                if str(row.get("match_id") or "") == match_id
            ],
        }],
        "ambiguous": [],
        "invalid": [],
        "duplicates": [],
    }

    applied = apply_reconciliation_plan(path, plan, dry_run=False)
    if not applied.get("persisted"):
        raise StrikerAPIIdentityError(
            "La persistance de la correspondance StrikerAPI n'a pas été confirmée."
        )
    return {
        "status": "registered",
        "match_id": match_id,
        "game_id": game_id,
        "source_scope": expected_scope,
        "backup_path": applied.get("backup_path"),
    }
