"""Politique temporelle stricte des données MatchIQ.

Une information ne peut entrer dans une prédiction que si elle était
**disponible** et **valide** à l'instant de décision. La date de la rencontre
n'est jamais une preuve de disponibilité : un résultat n'existe qu'après le
coup de sifflet final, et une statistique n'existe qu'après sa collecte.

Vocabulaire retenu (et exposé dans les rapports) :

* ``kickoff``       : date du coup d'envoi de la rencontre source.
* ``observed_at``    : instant d'observation annoncé par la source.
* ``captured_at``    : instant de collecte dans cette base (preuve d'accès).
* ``publication_at`` : meilleur horodatage de publication connu
  (``observed_at``, sinon ``updateAt`` fourni par le prestataire dans
  ``raw_json``). Jamais inventé : ``None`` si la source n'en fournit aucun.
* ``available_at``   : instant à partir duquel le système pouvait réellement
  disposer de la ligne = ``max(publication_at, captured_at)``. La collecte est
  la borne conservatrice : elle ne peut pas précéder l'accès réel.
* ``valid_from``     : instant de validité = fin de rencontre
  (``kickoff + MATCH_WINDOW``).
* ``decision_at``    : instant de la prédiction cible.

Une ligne n'est utilisable que si ``available_at <= decision_at`` **et**
``valid_from <= decision_at``.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

# 90 min de jeu + mi-temps + temps additionnel. Une rencontre ne peut pas être
# « terminée » plus tôt ; 120 min est donc une borne inférieure conservatrice.
MATCH_WINDOW = timedelta(minutes=120)

VALIDITY_RULE = (
    "disponible (available_at <= decision_at) ET valide "
    "(kickoff + 120 min <= decision_at)"
)


def parse_ts(value: Any) -> datetime | None:
    """Convertit un horodatage hétérogène (Z, offset, espace) en UTC aware."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        # SQLite ``datetime('now')`` produit « YYYY-MM-DD HH:MM:SS ».
        if len(text) >= 11 and text[10] == " ":
            text = text[:10] + "T" + text[11:]
        try:
            parsed = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def to_iso(value: Any) -> str | None:
    parsed = parse_ts(value)
    return parsed.isoformat() if parsed else None


def require_instant(value: Any, label: str = "as_of") -> datetime:
    parsed = parse_ts(value)
    if parsed is None:
        raise ValueError(f"{label} invalide ou absent : {value!r}")
    return parsed


def match_end(kickoff: Any) -> datetime | None:
    """Fin de rencontre au plus tôt (borne physique, pas une heure de publication)."""
    parsed = parse_ts(kickoff)
    return parsed + MATCH_WINDOW if parsed else None


def result_available_at(kickoff: Any) -> datetime | None:
    """Un résultat ne peut être connu qu'après la fin de la rencontre."""
    return match_end(kickoff)


def is_available_and_valid(
    *, kickoff: Any, available_at: Any, decision_at: Any
) -> tuple[bool, str]:
    """Verdict explicite, avec la raison du refus (jamais un simple booléen muet)."""
    decision = parse_ts(decision_at)
    if decision is None:
        return False, "decision_at_invalid"
    start = parse_ts(kickoff)
    end = match_end(kickoff)
    if start is None or end is None:
        return False, "kickoff_invalid"
    if start > decision:
        return False, "match_in_future"
    available = parse_ts(available_at)
    if available is None:
        return False, "availability_unknown"
    if available > decision:
        return False, "collected_after_decision"
    if end > decision:
        return False, "match_not_finished_at_decision"
    return True, "available_and_valid"


def _raw_update_at(raw_json: Any) -> datetime | None:
    """``updateAt`` du prestataire, seule publication exploitable hors observed_at."""
    if not raw_json:
        return None
    try:
        payload = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    for key in ("updateAt", "updatedAt", "updated_at", "lastUpdated"):
        if key in payload:
            parsed = parse_ts(payload.get(key))
            if parsed is not None:
                return parsed
    return None


def player_stat_availability(row: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Qualifie une ligne ``player_match_stats`` sans rien inventer.

    ``publication_at`` reste ``None`` quand la source ne fournit aucun
    horodatage de publication : la ligne est alors inutilisable en backtest
    strict, même si elle est conservée en base.
    """
    keys = row.keys() if hasattr(row, "keys") else row

    def _get(name: str) -> Any:
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            return None

    observed = parse_ts(_get("observed_at"))
    provider = _raw_update_at(_get("raw_json"))
    captured = parse_ts(_get("captured_at"))
    publication = observed or provider
    if observed is not None:
        proof = "observed_at"
    elif provider is not None:
        proof = "provider_update_at"
    else:
        proof = "none"
    candidates = [value for value in (publication, captured) if value is not None]
    available = max(candidates) if candidates else None
    return {
        "observed_at": observed.isoformat() if observed else None,
        "publication_at": publication.isoformat() if publication else None,
        "publication_proof": proof,
        "collected_at": captured.isoformat() if captured else None,
        "available_at": available.isoformat() if available else None,
        "valid_from": (
            match_end(_get("fixture_date")).isoformat()
            if match_end(_get("fixture_date"))
            else None
        ),
    }


def select_available_player_stats(
    rows: Iterable[Mapping[str, Any] | Any],
    decision_at: Any,
    *,
    audit: dict[str, int] | None = None,
) -> list[Any]:
    """Filtre instantané des statistiques joueurs, avec compteurs d'exclusion."""
    counters = audit if audit is not None else {}
    decision = parse_ts(decision_at)
    if decision is None:
        raise ValueError("decision_at invalide : filtrage temporel impossible.")
    kept: list[Any] = []
    for row in rows:
        availability = player_stat_availability(row)
        keys = row.keys() if hasattr(row, "keys") else row
        kickoff = row["fixture_date"] if "fixture_date" in keys else row.get("fixture_date")
        ok, reason = is_available_and_valid(
            kickoff=kickoff,
            available_at=availability["available_at"],
            decision_at=decision,
        )
        counters[reason] = counters.get(reason, 0) + 1
        if ok:
            kept.append(row)
    counters["kept"] = counters.get("kept", 0) + len(kept)
    return kept


def filter_finished_history(
    rows: Iterable[Any], decision_at: Any, *, kickoff_key: str = "kickoff"
) -> list[Any]:
    """Ne conserve que les rencontres réellement terminées à ``decision_at``.

    ``kickoff < decision_at`` ne suffit pas : une rencontre commencée 30 minutes
    plus tôt est encore en jeu, son score n'existe pas. On exige donc
    ``kickoff + 120 min <= decision_at``.
    """
    decision = require_instant(decision_at)
    kept = []
    for row in rows:
        try:
            kickoff = row[kickoff_key]
        except (KeyError, IndexError, TypeError):
            kickoff = None
        end = match_end(kickoff)
        if end is not None and end <= decision:
            kept.append(row)
    return kept


def player_stat_sql_guard(decision_at: Any) -> tuple[str, tuple[str, ...]]:
    """Garde SQL grossière (jour) : le filtrage exact reste fait en Python.

    Les formats d'horodatage de la base mélangent ``Z`` et ``+00:00`` ; une
    comparaison de chaînes serait incorrecte. On ne sélectionne donc ici que
    les lignes du jour ou antérieures, puis ``select_available_player_stats``
    applique l'instant exact.
    """
    decision = require_instant(decision_at)
    return "date(fixture_date) <= date(?)", (decision.date().isoformat(),)
