"""Couche de décision : probabilités du modèle contre cotes réelles.

Principes tenus par ce module :

- une cote absente, périmée ou incomplète ne produit **jamais** une décision de
  valeur : la sortie est « pas de pari » avec la raison ;
- la marge du bookmaker est retirée (méthode proportionnelle) avant toute
  comparaison, sinon un « edge » ne serait que le reflet du vig ;
- une valeur n'est déclarée `value_candidate` que si la probabilité provient
  d'un modèle **calibré hors échantillon** ; sinon la décision est
  `value_unconfirmed`, c'est-à-dire une piste à vérifier, pas une recommandation ;
- les cotes très improbables (< 3 %) et les modes `insufficient_data` sont
  écartés d'office (marché « à éviter »).
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

MIN_PROBABILITY = 0.03
MIN_EDGE_PERCENT = 3.0
KELLY_CAP = 0.05
CACHE_MAX_AGE_HOURS = 6
MANUAL_MAX_AGE_HOURS = 72

BOOK_SIDES = {"home_win": "home", "draw": "draw", "away_win": "away"}

DECISION_LABELS = {
    "value_candidate": "Candidat valeur (modèle calibré, non garanti)",
    "value_unconfirmed": "Écart positif, calibration insuffisante pour une valeur",
    "no_value": "Pas de valeur",
    "no_odds": "Cote absente",
    "avoid": "À éviter",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def devig_1x2(odds: dict[str, float]) -> dict[str, Any] | None:
    """Probabilités implicites sans marge (méthode proportionnelle)."""
    if set(odds) != {"home", "draw", "away"}:
        return None
    try:
        values = {side: float(odds[side]) for side in odds}
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(v) or v <= 1.0 for v in values.values()):
        return None
    raw = {side: 1.0 / value for side, value in values.items()}
    overround = sum(raw.values())
    if overround <= 0:
        return None
    return {
        "fair": {side: raw[side] / overround for side in raw},
        "overround": round(overround, 6),
        "margin": round(overround - 1.0, 6),
        "method": "proportionnel",
    }


def kelly_fraction(probability: float, odd: float, *, cap: float = KELLY_CAP) -> float:
    """Fraction de Kelly, jamais négative, plafonnée (sécurité)."""
    if odd is None or odd <= 1.0 or probability is None:
        return 0.0
    b = float(odd) - 1.0
    fraction = (float(probability) * float(odd) - 1.0) / b
    if not math.isfinite(fraction) or fraction <= 0:
        return 0.0
    return round(min(cap, fraction), 6)


def _normalize_manual_row(row: sqlite3.Row) -> tuple[str | None, float | None]:
    market = str(row["market"] or "").strip().casefold()
    selection = str(row["selection"] or "").strip().casefold()
    if market not in {"1x2", "1n2", "match winner", "match result", "resultat", "résultat"}:
        return None, None
    mapping = {
        "home": "home", "1": "home", "domicile": "home", "home_win": "home",
        "draw": "draw", "x": "draw", "nul": "draw", "draw_no_bet": None,
        "away": "away", "2": "away", "extérieur": "away", "exterieur": "away",
        "away_win": "away",
    }
    side = mapping.get(selection)
    if side is None:
        return None, None
    try:
        odd = float(row["decimal_odd"])
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(odd) or odd <= 1.0:
        return None, None
    return side, odd


def collect_odds(
    conn: sqlite3.Connection, match: dict[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Cotes 1N2 disponibles pour un match : saisie manuelle puis cache local.

    Retourne toujours un dictionnaire : `status` vaut `fresh`, `stale`,
    `incomplete` ou `missing`. Aucune cote n'est reconstruite.
    """
    now = now or _now()
    match_id = str(match.get("id") or "")
    result: dict[str, Any] = {
        "status": "missing",
        "fresh": False,
        "odds": {},
        "source": None,
        "bookmakers": {},
        "captured_at": None,
        "age_hours": None,
        "reason": "Aucune cote 1N2 enregistrée pour ce match.",
    }

    candidates: list[dict[str, Any]] = []

    # Les snapshots permettent de recalculer une probabilité sans marge avec
    # le bookmaker qui a réellement fourni chaque cote. Une cote « meilleure
    # par issue » ne doit jamais être comparée à la marge d'un autre book.
    if _has_table(conn, "matchiq_odds_snapshots"):
        rows = conn.execute(
            "SELECT bookmaker, selection, odd, captured_at FROM matchiq_odds_snapshots "
            "WHERE match_id=? AND market IN ('Match Winner','1x2') "
            "ORDER BY captured_at DESC", (match_id,),
        ).fetchall()
        # Les trois issues d'un même book doivent provenir de la même capture.
        # Sans cette clé, une cote domicile de 09:00 pourrait être comparée à
        # une marge calculée avec un nul de 14:00 : le chiffre serait vrai mais
        # ne décrirait aucun marché réellement observable.
        by_book_time: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
        for row in rows:
            side = str(row["selection"] or "").casefold()
            if side not in {"home", "draw", "away"}:
                continue
            book = str(row["bookmaker"] or "bookmaker inconnu")
            captured = str(row["captured_at"] or "")
            key = (book, captured)
            if side not in by_book_time[key]:
                by_book_time[key][side] = {"odd": float(row["odd"]),
                                           "captured_at": row["captured_at"]}
        complete = {key: sides for key, sides in by_book_time.items()
                    if set(sides) == {"home", "draw", "away"}}
        if complete:
            # Capture complète la plus récente : toutes les issues affichées
            # partagent ainsi le même horodatage, même si les books diffèrent.
            latest_key = max(complete, key=lambda item: item[1])
            captured_at = latest_key[1]
            books_at_latest = {
                book: sides for (book, captured), sides in complete.items()
                if captured == captured_at
            }
            odds = {}
            bookmakers = {}
            fair_by_side = {}
            margin_by_side = {}
            for side in ("home", "draw", "away"):
                book, item = max(
                    ((book, sides[side]) for book, sides in books_at_latest.items()),
                    key=lambda pair: pair[1]["odd"],
                )
                odds[side] = item["odd"]
                bookmakers[side] = book
                book_sides = {key: value["odd"] for key, value in books_at_latest[book].items()}
                devig = devig_1x2(book_sides) or {}
                fair_by_side[side] = (devig.get("fair") or {}).get(side)
                margin_by_side[side] = devig.get("margin")
            candidates.append({
                "source": "API-Football (snapshots)",
                "odds": odds,
                "bookmakers": bookmakers,
                "fair_by_side": fair_by_side,
                "margin_by_side": margin_by_side,
                "captured_at": captured_at,
                "max_age_hours": CACHE_MAX_AGE_HOURS,
                "mixed_bookmakers": len(set(bookmakers.values())) > 1,
                "same_capture_time": True,
                "priority": 1,
            })

    if _has_table(conn, "matchiq_manual_odds"):
        try:
            rows = conn.execute(
                "SELECT bookmaker, market, selection, decimal_odd, captured_at, source "
                "FROM matchiq_manual_odds WHERE match_id=? ORDER BY captured_at DESC",
                (match_id,),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        manual = {"home": {}, "draw": {}, "away": {}}
        captured = None
        bookmakers: dict[str, str] = {}
        for row in rows:
            side, odd = _normalize_manual_row(row)
            if side is None:
                continue
            manual[side][row["captured_at"]] = odd
            bookmakers[side] = row["bookmaker"] or "saisie manuelle"
        for side, values in manual.items():
            if values:
                latest = max(values)
                captured = max(captured, latest) if captured else latest
        odds = {
            side: max(values.values())
            for side, values in manual.items()
            if values
        }
        if odds:
            candidates.append(
                {
                    "source": "saisie manuelle",
                    "odds": odds,
                    "bookmakers": bookmakers,
                    "captured_at": captured,
                    "max_age_hours": MANUAL_MAX_AGE_HOURS,
                    "priority": 0,
                }
            )

    if _has_table(conn, "matchiq_odds_cache"):
        fixture = match_id.split(":", 1)[1] if ":" in match_id else match_id
        try:
            row = conn.execute(
                "SELECT odds_json, captured_at, status FROM matchiq_odds_cache "
                "WHERE match_id=? OR fixture_id=? ORDER BY captured_at DESC LIMIT 1",
                (match_id, fixture),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is not None and str(row["status"] or "").lower() == "ok":
            try:
                payload = json.loads(row["odds_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            odds = {}
            bookmakers = {}
            if isinstance(payload, dict):
                for side in ("home", "draw", "away"):
                    item = payload.get(side)
                    value = item.get("odd") if isinstance(item, dict) else item
                    try:
                        odd = float(value)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(odd) and odd > 1:
                        odds[side] = odd
                        if isinstance(item, dict) and item.get("bookmaker"):
                            bookmakers[side] = item["bookmaker"]
            if odds:
                candidates.append(
                    {
                        "source": "API-Football (cache)",
                        "odds": odds,
                        "bookmakers": bookmakers,
                        "captured_at": row["captured_at"],
                        "max_age_hours": CACHE_MAX_AGE_HOURS,
                        "fair_by_side": (devig_1x2(odds) or {}).get("fair") if set(odds) == {"home", "draw", "away"} else None,
                        "mixed_bookmakers": len(set(bookmakers.values())) > 1,
                        "priority": 2,
                    }
                )

    if not candidates:
        return result

    def _candidate_rank(candidate: dict[str, Any]) -> tuple[int, int, int, float]:
        captured = _parse(candidate.get("captured_at"))
        age = (now - captured).total_seconds() / 3600.0 if captured else 10**9
        fresh = captured is not None and 0 <= age <= candidate["max_age_hours"]
        complete = set(candidate["odds"]) == {"home", "draw", "away"}
        # Une saisie manuelle fraîche prémultiplie sur une collecte API
        # équivalente ; une cote périmée ne gagne jamais contre une fraîche.
        return (int(fresh and complete), int(complete), -int(candidate.get("priority", 9)), -age)

    chosen = max(candidates, key=_candidate_rank)
    captured = _parse(chosen.get("captured_at"))
    odds = chosen["odds"]
    fresh = False
    age_hours = None
    if captured is not None:
        age_hours = round((now - captured).total_seconds() / 3600.0, 2)
        fresh = 0 <= age_hours <= chosen["max_age_hours"]
    complete = set(odds) == {"home", "draw", "away"}
    status = "fresh" if (fresh and complete) else ("incomplete" if not complete else "stale")
    reason = {
        "fresh": "Cotes complètes et récentes.",
        "incomplete": "Les trois issues 1N2 ne sont pas disponibles.",
        "stale": "Cote trop ancienne pour être confrontée au modèle.",
    }[status]
    devig = devig_1x2(odds) if complete and not chosen.get("mixed_bookmakers") else None
    fair_by_side = chosen.get("fair_by_side") or ((devig or {}).get("fair") or {})
    return {
        "status": status,
        "fresh": status == "fresh",
        "odds": odds,
        "source": chosen["source"],
        "bookmakers": chosen.get("bookmakers") or {},
        "captured_at": chosen.get("captured_at"),
        "age_hours": age_hours,
        "reason": reason,
        "devig": devig,
        "overround": (devig or {}).get("overround"),
        "margin": (devig or {}).get("margin"),
        "devig_method": (devig or {}).get("method"),
        "fair_by_side": fair_by_side,
        "margin_by_side": chosen.get("margin_by_side") or {},
        "mixed_bookmakers": bool(chosen.get("mixed_bookmakers")),
        "same_capture_time": bool(chosen.get("same_capture_time", False)),
    }


def market_decision(
    market: str,
    probability: float | None,
    *,
    label: str | None = None,
    odd: float | None = None,
    fair_probability: float | None = None,
    model_mode: str | None = None,
    calibrated: bool = False,
    value_eligible: bool | None = None,
    odds_fresh: bool = True,
    book_margin: float | None = None,
) -> dict[str, Any]:
    """Décision pour un marché : valeur, pas de valeur, ou abstention motivée.

    `calibrated` indique qu'un modèle hors échantillon existe ; `value_eligible`
    exige en plus un gain de calibration démontré. Par défaut, l'ancien contrat
    (`calibrated=True` suffit) est conservé pour les appelants existants.
    """
    eligible = bool(calibrated) if value_eligible is None else bool(value_eligible)
    reasons: list[str] = []
    entry: dict[str, Any] = {
        "market": market,
        "label": label or market,
        "model_probability": None if probability is None else round(float(probability), 6),
        "model_probability_percent": None if probability is None else round(float(probability) * 100, 2),
        "real_odds": None if odd is None else round(float(odd), 3),
        "bookmaker_margin": None if book_margin is None else round(float(book_margin), 6),
        "market_probability": None if fair_probability is None else round(float(fair_probability), 6),
        "implied_probability_gross": None if odd is None else round(1.0 / float(odd), 6),
        "edge_percent": None,
        "edge_gross_percent": None,
        "edge_fair_percent": None,
        "expected_value_per_unit": None,
        "kelly_fraction": 0.0,
        "stake_suggested_percent": None,
        "decision": "avoid",
        "decision_label": DECISION_LABELS["avoid"],
        "reasons": reasons,
    }
    if probability is None:
        reasons.append("probabilité_absente")
        return entry
    if model_mode in {"insufficient_data", "abstain"}:
        reasons.append("donnees_insuffisantes")
        return entry
    if probability < MIN_PROBABILITY:
        reasons.append("probabilite_trop_faible")
        return entry
    if odd is None:
        entry["decision"] = "no_odds"
        entry["decision_label"] = DECISION_LABELS["no_odds"]
        reasons.append("cote_absente")
        return entry

    gross_probability = 1.0 / float(odd)
    ev = float(probability) * float(odd) - 1.0
    edge_gross = float(probability) - gross_probability
    edge_fair = None if fair_probability is None else float(probability) - float(fair_probability)
    entry["implied_probability_gross"] = round(gross_probability, 6)
    entry["edge_gross_percent"] = round(edge_gross * 100, 3)
    entry["edge_fair_percent"] = None if edge_fair is None else round(edge_fair * 100, 3)
    entry["expected_value_per_unit"] = round(ev, 6)
    # `edge_percent` reste l'alias historique de l'edge sans marge.
    entry["edge_percent"] = entry["edge_fair_percent"]
    entry["kelly_fraction"] = kelly_fraction(float(probability), float(odd))

    if not odds_fresh:
        entry["decision"] = "no_value"
        entry["decision_label"] = DECISION_LABELS["no_value"]
        reasons.append("cote_perimee")
        return entry
    if fair_probability is None:
        entry["decision"] = "no_value"
        entry["decision_label"] = DECISION_LABELS["no_value"]
        reasons.append("probabilite_sans_marge_absente")
        return entry
    if ev * 100 <= MIN_EDGE_PERCENT:
        entry["decision"] = "no_value"
        entry["decision_label"] = DECISION_LABELS["no_value"]
        reasons.append("esperance_insuffisante")
        return entry

    if not calibrated or not eligible:
        entry["decision"] = "value_unconfirmed"
        entry["decision_label"] = DECISION_LABELS["value_unconfirmed"]
        reasons.append(
            "calibration_non_validee" if not calibrated
            else "calibration_sans_gain_hors_echantillon"
        )
        reasons.append("verification_humaine_requise")
        return entry

    entry["decision"] = "value_candidate"
    entry["decision_label"] = DECISION_LABELS["value_candidate"]
    entry["stake_suggested_percent"] = round(entry["kelly_fraction"] * 100, 3)
    reasons.append("esperance_positive")
    reasons.append("modele_calibre_hors_echantillon")
    return entry


def match_verdict(
    markets: list[dict[str, Any]],
    odds_meta: dict[str, Any],
    *,
    model_mode: str | None = None,
) -> dict[str, Any]:
    """Verdict global d'une rencontre, dérivé des décisions par marché."""
    value = [m for m in markets if m["decision"] == "value_candidate"]
    unconfirmed = [m for m in markets if m["decision"] == "value_unconfirmed"]
    no_value = [m for m in markets if m["decision"] == "no_value"]
    avoid = [m for m in markets if m["decision"] == "avoid"]
    no_odds = [m for m in markets if m["decision"] == "no_odds"]

    verdict_reasons: list[str] = []
    if not odds_meta.get("fresh"):
        verdict_reasons.append(f"cotes_{odds_meta.get('status', 'missing')}")
    if model_mode in {"insufficient_data", "abstain"}:
        verdict = "avoid"
        verdict_reasons.append("donnees_insuffisantes")
    elif odds_meta.get("status") == "stale":
        verdict = "stale_odds"
        verdict_reasons.append("cotes_perimees_aucune_valeur")
    elif value:
        # Un marché calibré et une cote fraîche ne suffisent pas à prouver
        # une rentabilité. On conserve donc le vocabulaire prudent de 3.2.
        verdict = "value_candidate"
        verdict_reasons.append("au_moins_un_marche_a_valeur_confirmee")
        if odds_meta.get("mixed_bookmakers"):
            # Les trois issues viennent de books différents : chaque cote est
            # comparée à la marge de son propre book, jamais à un marché
            # recomposé. Le verdict reste un candidat, avec cette réserve.
            verdict_reasons.append("cotes_bookmakers_melanges")
    elif unconfirmed:
        verdict = "watch"
        verdict_reasons.append("ecart_positif_non_confirme")
    elif no_value:
        verdict = "no_bet"
        verdict_reasons.append("aucune_esperance_suffisante")
    elif not (value or unconfirmed or no_value) and no_odds:
        # Aucun marché n'a pu être confronté à une cote : ce n'est pas un
        # mauvais match, c'est un match sans cote. La distinction évite une
        # conclusion trompeuse (les marchés écartés pour cause de probabilité
        # trop faible ne doivent pas se transformer en « rencontre à éviter »).
        verdict = "no_odds"
        verdict_reasons.append("aucune_cote_pour_aucun_marche")
    else:
        verdict = "avoid"
        verdict_reasons.append("aucun_marche_exploitable")
    return {
        "verdict": verdict,
        "verdict_label": {
            "value_candidate": "Candidat valeur sur au moins un marché — non garanti",
            "watch": "Écart positif mais calibration insuffisante — ne pas parier",
            "no_bet": "Aucune valeur : ne pas parier",
            "no_odds": "Aucune cote disponible : rien à évaluer",
            "avoid": "Rencontre à éviter",
            "stale_odds": "Cotes périmées : ne pas parier",
        }[verdict],
        "reasons": verdict_reasons,
        "value_markets": [m["market"] for m in value],
        "unconfirmed_markets": [m["market"] for m in unconfirmed],
        "no_value_markets": [m["market"] for m in no_value],
        "avoid_markets": [m["market"] for m in avoid],
        "markets_without_odds": [m["market"] for m in no_odds],
    }


def build_decision(
    conn: sqlite3.Connection,
    match: dict[str, Any],
    prediction: dict[str, Any],
    *,
    calibration: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Décision complète pour un match : cotes, marchés, verdict, limites."""
    odds_meta = collect_odds(conn, match, now=now)
    probabilities = prediction.get("market_probabilities") or {}
    labels = prediction.get("market_labels") or {}
    context = prediction.get("unified_context") or {}
    mode = context.get("mode")
    availability = context.get("availability") or {}

    calibration = calibration or {}
    validated = set(calibration.get("validated_markets") or [])
    value_eligible = set(calibration.get("value_eligible_markets") or [])
    calibration_models = calibration.get("models") or {}
    devig = odds_meta.get("devig") or {}
    fair = odds_meta.get("fair_by_side") or devig.get("fair") or {}

    markets = []
    calibration_used_markets: set[str] = set()
    calibration_applied_markets: set[str] = set()
    effective_value_eligible: set[str] = set()
    for market, probability in probabilities.items():
        side = BOOK_SIDES.get(market)
        odd = (odds_meta.get("odds") or {}).get(side) if side else None

        calibration_model = (
            calibration_models.get(market)
            if isinstance(calibration_models, dict) else None
        )
        calibration_ready = (
            probability is not None
            and market in validated
            and isinstance(calibration_model, dict)
            and isinstance(calibration_model.get("parameters"), dict)
        )
        if calibration_ready:
            params = calibration_model["parameters"]
            try:
                a, b = float(params["a"]), float(params["b"])
                if not (math.isfinite(a) and math.isfinite(b)):
                    raise ValueError("Non-finite calibration parameters")
            except (KeyError, TypeError, ValueError, OverflowError):
                calibration_ready = False

        decision_probability = probability
        if calibration_ready:
            from backend.app.v3.learning import apply as apply_calibration

            decision_probability = apply_calibration(float(probability), calibration_model)
            calibration_used_markets.add(market)
            if str(calibration_model.get("method") or "").casefold() != "identity":
                calibration_applied_markets.add(market)

        market_value_eligible = calibration_ready and market in value_eligible
        if market_value_eligible:
            effective_value_eligible.add(market)

        entry = market_decision(
            market,
            decision_probability,
            label=labels.get(market),
            odd=odd,
            fair_probability=fair.get(side) if side else None,
            model_mode=mode,
            calibrated=calibration_ready,
            value_eligible=market_value_eligible,
            odds_fresh=bool(odds_meta.get("fresh")),
            book_margin=(odds_meta.get("margin_by_side") or {}).get(side) if side else None,
        )
        entry["model_probability_raw"] = (
            round(float(probability), 6) if probability is not None else None
        )
        entry["model_probability_calibrated"] = (
            round(float(decision_probability), 6) if calibration_ready else None
        )
        entry["calibration_method"] = (
            calibration_model.get("method") if calibration_ready else None
        )
        entry["calibration_applied"] = bool(
            calibration_ready
            and str(calibration_model.get("method") or "").casefold() != "identity"
        )
        markets.append(entry)
    order = {"value_candidate": 0, "value_unconfirmed": 1, "no_value": 2,
             "avoid": 3, "no_odds": 4}
    markets.sort(key=lambda item: (order.get(item["decision"], 9), item["market"]))

    verdict = match_verdict(markets, odds_meta, model_mode=mode)
    limitations = [
        "Les probabilités du modèle sont une estimation, pas une certitude.",
        "La marge du bookmaker est retirée proportionnellement : le vrai prix reste incertain.",
    ]
    if not odds_meta.get("fresh"):
        limitations.append("Aucune cote fraîche et complète : aucune décision de valeur n'est possible.")
    if not calibration_used_markets:
        limitations.append(
            "Aucun calibrateur validé avec paramètres utilisables : les probabilités brutes sont conservées."
        )
    elif not effective_value_eligible:
        limitations.append(
            "Les marchés calibrés ne démontrent pas de gain de calibration suffisant : "
            "aucun candidat valeur n'est publié."
        )
    if mode in {"collective_only", "insufficient_data"}:
        limitations.append(
            f"Contexte {mode} : les données individuelles ne sont pas suffisantes pour ce match."
        )

    return {
        "match": {
            "id": match.get("id"),
            "competition": match.get("competition"),
            "home_team": match.get("home_team"),
            "away_team": match.get("away_team"),
            "kickoff": match.get("kickoff"),
        },
        "model": {
            "mode": mode,
            "version": (prediction.get("model") or {}).get("version"),
            "expected_goals": context.get("expected_goals"),
            "as_of": context.get("as_of"),
            "inputs_hash": context.get("inputs_hash"),
            "context_version": context.get("context_version"),
        },
        "availability": {
            "as_of": availability.get("as_of"),
            "match_date": availability.get("match_date"),
            "source": availability.get("source"),
            "count": len(availability.get("events") or []),
            "confirmed": availability.get("confirmed", 0),
            "uncertain": availability.get("uncertain", 0),
            "events": availability.get("events") or [],
        },
        "odds": odds_meta,
        "verdict": verdict,
        "markets": markets,
        "calibration": {
            "validated_markets": sorted(calibration_used_markets),
            "value_eligible_markets": sorted(effective_value_eligible),
            "applied_markets": sorted(calibration_applied_markets),
            "status": calibration.get("status", "absent"),
        },
        "limits": limitations,
        "generated_at": _now().isoformat(),
    }
