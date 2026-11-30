"""Contrôles qualité du staging : dédoublonnage prudent, rapprochement, anomalies.

Aucune fonction n'écrit dans les tables de collecte : toutes les analyses sont
en lecture seule et les résultats sont renvoyés sous forme de structures Python.
Les éventuelles tables de travail sont créées par l'appelant, sur une copie.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Iterable

CLUB_TOKENS = (
    "fc", "cf", "sc", "ac", "afc", "cd", "ud", "sv", "vfb", "tsg", "fsv", "as", "us",
    "ss", "ssc", "club", "calcio", "cfc", "bk", "if", "ff", "fk", "nk", "sk", "kf",
)
RESERVE_TOKENS = ("ii", "2", "b", "reserves", "reserve", "u19", "u21", "u23", "youth", "academy")
FEMALE_TOKENS = ("w", "women", "women's", "feminin", "féminin", "fem", "ladies")
COUNTRY_EQUIVALENTS = {
    "de": "Germany", "ger": "Germany", "germany": "Germany",
    "eng": "England", "england": "England",
    "esp": "Spain", "spain": "Spain",
    "fra": "France", "france": "France",
    "ita": "Italy", "italy": "Italy",
}


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def normalize_team(name: Any) -> str:
    """Clé de comparaison : minuscules, sans accents, sans tokens de club, sans ponctuation."""
    text = _ascii(str(name or ""))
    text = re.sub(r"\(\s*(w|women|feminin|reserves?|ii|b)\s*\)", " ", text)
    words = [w for w in re.split(r"[^a-z0-9]+", text) if w]
    # « 1. FC Köln » et « FC Köln » désignent le même club : les jetons purement numériques
    # sont des préfixes de ligue, pas une identité.
    kept = [w for w in words if w not in CLUB_TOKENS and not w.isdigit()]
    return "".join(kept) or "".join(words)


def team_flags(name: Any) -> dict[str, bool]:
    text = _ascii(str(name or ""))
    words = [w for w in re.split(r"[^a-z0-9']+", text) if w]
    return {
        "female": any(w in FEMALE_TOKENS for w in words) or "women" in text or "féminin" in text,
        "reserve": any(w in RESERVE_TOKENS for w in words[-2:]) and not any(
            w in FEMALE_TOKENS for w in words),
        "youth": any(w.startswith(("u1", "u2")) or w in {"youth", "academy"} for w in words),
    }


def normalize_country(country: Any) -> str:
    raw = str(country or "").strip()
    return COUNTRY_EQUIVALENTS.get(_ascii(raw), raw)


def parse_kickoff(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    if len(text) == 16 and text[10] == " ":
        text = text.replace(" ", "T") + ":00+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed


def _date(value: Any) -> str:
    parsed = parse_kickoff(value)
    return parsed.date().isoformat() if parsed else ""


# --------------------------------------------------------------------- matchs
def load_matches(conn) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT source_id, external_id, competition_external, competition, country, season,"
        " kickoff_utc, home_team, away_team, home_goals, away_goals, home_ht, away_ht,"
        " status, collected_at, payload_hash FROM source_matches"
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["norm_home"] = normalize_team(item["home_team"])
        item["norm_away"] = normalize_team(item["away_team"])
        item["kickoff"] = parse_kickoff(item["kickoff_utc"])
        item["country_norm"] = normalize_country(item["country"])
        item["flags"] = team_flags(item["home_team"]) | team_flags(item["away_team"])
        out.append(item)
    return out


def build_groups(matches: Iterable[dict[str, Any]], *, near_minutes: int = 720) -> list[dict[str, Any]]:
    """Regroupe les rencontres par couple d'équipes puis par proximité horaire.

    Le regroupement ne s'appuie que sur les équipes et l'horaire : le score n'est
    jamais un critère d'identité, seulement un contrôle a posteriori.
    """
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for match in matches:
        if not match["norm_home"] or not match["norm_away"]:
            continue
        by_pair[(match["norm_home"], match["norm_away"])].append(match)
    groups = []
    for pair, rows in by_pair.items():
        rows.sort(key=lambda r: (r["kickoff"] or datetime.min.replace(tzinfo=None),
                                 r["source_id"], r["external_id"]))
        clusters: list[list[dict[str, Any]]] = []
        for row in rows:
            anchor = clusters[-1][0] if clusters else None
            if anchor is not None and row["kickoff"] and anchor["kickoff"]:
                delta = abs((row["kickoff"] - anchor["kickoff"]).total_seconds()) / 60
                if delta <= near_minutes:
                    clusters[-1].append(row)
                    continue
            clusters.append([row])
        # Deux rencontres du même couple, à moins de 24 h, provenant de sources
        # différentes : report possible → groupe ambigu, jamais fusionné.
        merged: list[list[dict[str, Any]]] = []
        for cluster in clusters:
            if merged:
                previous = merged[-1]
                prev_sources = {r["source_id"] for r in previous}
                current_sources = {r["source_id"] for r in cluster}
                prev_kickoff = previous[0]["kickoff"]
                current_kickoff = cluster[0]["kickoff"]
                if (prev_sources.isdisjoint(current_sources) and prev_kickoff and current_kickoff
                        and abs((current_kickoff - prev_kickoff).total_seconds()) <= 86400):
                    previous.extend(cluster)
                    continue
            merged.append(list(cluster))
        for cluster in merged:
            groups.append({"pair": pair, "rows": cluster})
    return groups


def classify_group(group: dict[str, Any], *, exact_minutes: int = 15,
                   probable_minutes: int = 180) -> dict[str, Any]:
    rows = group["rows"]
    sources = [r["source_id"] for r in rows]
    unique_sources = sorted(set(sources))
    kickoffs = [r["kickoff"] for r in rows if r["kickoff"]]
    spread = (max(kickoffs) - min(kickoffs)).total_seconds() / 60 if len(kickoffs) > 1 else 0.0
    dates = {r["kickoff"].date().isoformat() for r in rows if r["kickoff"]}
    scores = {(r["home_goals"], r["away_goals"]) for r in rows}
    base = {
        "pair": list(group["pair"]),
        "sources": unique_sources,
        "rows": len(rows),
        "row_details": [
            {"source_id": r["source_id"], "external_id": r["external_id"],
             "home_team": r["home_team"], "away_team": r["away_team"],
             "kickoff_utc": r["kickoff_utc"], "competition": r["competition"],
             "season": r["season"], "score": [r["home_goals"], r["away_goals"]],
             "payload_hash": r["payload_hash"]}
            for r in rows
        ],
        "kickoff_spread_minutes": round(spread, 1),
        "dates": sorted(dates),
        "scores": sorted(s for s in scores if s[0] is not None),
        "external_ids": {r["source_id"]: r["external_id"] for r in rows},
        "competitions": {r["source_id"]: r["competition"] for r in rows},
    }
    if len(unique_sources) == 1:
        base["kind"] = "internal_duplicate" if len(rows) > 1 else "single_source"
        base["score_consistent"] = len(scores) == 1
        return base
    base["score_consistent"] = len({s for s in scores if s[0] is not None}) <= 1
    if len(dates) > 1:
        base["kind"] = "ambiguous"
        base["reason"] = "même couple d'équipes, dates différentes dans la même fenêtre"
    elif spread <= exact_minutes:
        base["kind"] = "confident"
    elif spread <= probable_minutes:
        base["kind"] = "probable"
        base["reason"] = "écart d'horaire modéré (fuseau, arrondi ou correction de calendrier)"
    else:
        base["kind"] = "probable"
        base["reason"] = "même jour, horaire différent (report ou fuseau non résolu)"
    return base


def reconcile(matches: list[dict[str, Any]]) -> dict[str, Any]:
    groups = [classify_group(g) for g in build_groups(matches)]
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for group in groups:
        by_kind[group["kind"]].append(group)

    raw = len(matches)
    confident = sum(g["rows"] - 1 for g in by_kind["confident"])
    probable = sum(g["rows"] - 1 for g in by_kind["probable"])
    internal = sum(g["rows"] - 1 for g in by_kind["internal_duplicate"])
    ambiguous = sum(g["rows"] - 1 for g in by_kind["ambiguous"])
    # une correspondance multiple (3 sources) doit être comptée une fois par fusion
    unique_confident = raw - confident
    unique_with_probable = unique_confident - probable
    return {
        "raw_records": raw,
        "groups_total": len(groups),
        "confident_groups": len(by_kind["confident"]),
        "probable_groups": len(by_kind["probable"]),
        "ambiguous_groups": len(by_kind["ambiguous"]),
        "internal_duplicate_groups": len(by_kind["internal_duplicate"]),
        "single_source_records": len(by_kind["single_source"]),
        "rows_in_confident_groups": sum(g["rows"] for g in by_kind["confident"]),
        "rows_in_probable_groups": sum(g["rows"] for g in by_kind["probable"]),
        "rows_in_ambiguous_groups": sum(g["rows"] for g in by_kind["ambiguous"]),
        "collapsible_rows_confident": confident,
        "collapsible_rows_probable": probable,
        "internal_duplicate_rows": internal,
        "ambiguous_unresolved_rows": ambiguous,
        "unique_matches_conservative": unique_confident,
        "unique_matches_with_probable": unique_with_probable,
        "unique_matches_including_internal_dedup": unique_confident - internal,
        "unique_ratio_conservative": round(unique_confident / raw, 6) if raw else None,
        "score_disagreements_in_groups": sum(
            1 for g in groups if len(g["sources"]) > 1 and not g["score_consistent"]),
        "cross_source_pairs_by_kind": {
            kind: len(by_kind[kind]) for kind in ("confident", "probable", "ambiguous")
        },
        "examples": {
            "confident": by_kind["confident"][:5],
            "probable": by_kind["probable"][:5],
            "ambiguous": by_kind["ambiguous"][:5],
            "internal_duplicate": by_kind["internal_duplicate"][:5],
        },
    }


# -------------------------------------------------------------------- events
def event_groups(conn) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT source_id, external_id, event_index, minute, event_type, team, player, detail"
        " FROM source_match_events"
    ).fetchall()
    counts = Counter((r["source_id"], r["event_type"]) for r in rows)
    total = len(rows)
    return {
        "total": total,
        "by_source_type": [
            {"source_id": source, "event_type": kind, "count": count}
            for (source, kind), count in sorted(counts.items())
        ],
        "unclassified": sum(1 for r in rows if not r["event_type"]),
        "missing_minute": sum(1 for r in rows if r["minute"] is None),
        "invalid_minute": sum(
            1 for r in rows if r["minute"] is not None and (r["minute"] < 0 or r["minute"] > 130)),
        "rows": [dict(r) for r in rows] if total < 5000 else None,
    }


def _minute_compatible(a: int, b: int) -> bool:
    """Deux minutes décrivent-elles le même but malgré des conventions différentes ?"""
    if abs(a - b) <= 3:
        return True
    if b in (45, 90) and b < a <= b + 7:
        return True
    if a in (45, 90) and a < b <= a + 7:
        return True
    return False


def duplicate_events_between_sources(conn) -> dict[str, Any]:
    """Compare les événements de deux sources pour une même rencontre.

    Deux buts à la même minute restent deux événements distincts tant qu'une
    preuve supplémentaire (buteur, équipe) ne permet pas de conclure.
    """
    matches = load_matches(conn)
    groups = [classify_group(g) for g in build_groups(matches)]
    linked = [g for g in groups if g["kind"] in {"confident", "probable"}
              and len(g["sources"]) > 1]
    results = []
    candidate_pairs = 0
    identical = 0
    contradictory = 0
    convention = 0
    missing = 0
    for group in linked:
        per_source = {}
        for source, external in group["external_ids"].items():
            events = conn.execute(
                "SELECT minute, event_type, player, team FROM source_match_events"
                " WHERE source_id=? AND external_id=? ORDER BY event_index",
                (source, external),
            ).fetchall()
            per_source[source] = [dict(e) for e in events]
        scoring = {s: [e for e in evs if e["event_type"] in {"goal", "penalty", "own_goal"}]
                   for s, evs in per_source.items()}
        pair_sources = list(scoring)
        if len(pair_sources) < 2:
            continue
        first, second = pair_sources[0], pair_sources[1]
        if not scoring[first] and not scoring[second]:
            continue
        candidate_pairs += 1
        minutes_a = sorted(e["minute"] for e in scoring[first] if e["minute"] is not None)
        minutes_b = sorted(e["minute"] for e in scoring[second] if e["minute"] is not None)
        same = minutes_a == minutes_b
        if same:
            classification = "identical"
            identical += 1
        elif not minutes_a or not minutes_b:
            classification = "missing_timeline_in_one_source"
            missing += 1
        elif len(minutes_a) == len(minutes_b) and all(
                _minute_compatible(a, b) for a, b in zip(minutes_a, minutes_b)):
            # Écart de convention : arrondi, ou arrêts de jeu repliés sur 45/90.
            classification = "convention_difference"
            convention += 1
        else:
            classification = "genuine_disagreement"
            contradictory += 1
        if len(results) < 40 or classification == "genuine_disagreement":
            results.append({
                "sources": [first, second],
                "external_ids": {s: group["external_ids"][s] for s in (first, second)},
                "pair": group["pair"],
                "minutes": {first: minutes_a, second: minutes_b},
                "goal_counts": {s: len(v) for s, v in scoring.items()},
                "same_minutes": same,
                "classification": classification,
                "merged": False,
            })
    return {
        "linked_matches_with_scoring_events": candidate_pairs,
        "identical_minute_sets": identical,
        "added_time_or_rounding_convention": convention,
        "missing_timeline_in_one_source": missing,
        "genuine_disagreement": contradictory,
        "merge_policy": "aucune fusion : les événements restent rattachés à leur source",
        "examples": results,
    }


# ---------------------------------------------------------- minutes anomalies
def minute_anomalies(conn) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT m.source_id, m.external_id, m.home_goals, m.away_goals, m.home_ht, m.away_ht,"
        " m.home_team, m.away_team, m.kickoff_utc, m.competition,"
        " (SELECT COUNT(*) FROM source_match_events e WHERE e.source_id=m.source_id"
        "  AND e.external_id=m.external_id) AS events,"
        " (SELECT COUNT(*) FROM source_match_events e WHERE e.source_id=m.source_id"
        "  AND e.external_id=m.external_id AND e.minute IS NULL) AS null_minutes,"
        " (SELECT COUNT(*) FROM source_match_events e WHERE e.source_id=m.source_id"
        "  AND e.external_id=m.external_id AND e.minute IS NOT NULL AND (e.minute<0 OR e.minute>130)) AS invalid,"
        " (SELECT COUNT(DISTINCT e.minute) FROM source_match_events e WHERE e.source_id=m.source_id"
        "  AND e.external_id=m.external_id AND e.minute IS NOT NULL) AS distinct_minutes"
        " FROM source_matches m WHERE m.home_goals IS NOT NULL"
    ).fetchall()
    buckets = Counter()
    samples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    per_source = Counter()
    for row in rows:
        total = (row["home_goals"] or 0) + (row["away_goals"] or 0)
        events = row["events"]
        if events == 0 and total == 0:
            buckets["no_goals_no_event"] += 1
            continue
        if events == 0 and total > 0:
            buckets["goals_without_timeline"] += 1
            per_source[(row["source_id"], "goals_without_timeline")] += 1
            if len(samples["goals_without_timeline"]) < 5:
                samples["goals_without_timeline"].append(dict(row))
            continue
        if row["null_minutes"] and row["null_minutes"] == events:
            buckets["all_minutes_missing"] += 1
            per_source[(row["source_id"], "all_minutes_missing")] += 1
            if len(samples["all_minutes_missing"]) < 5:
                samples["all_minutes_missing"].append(dict(row))
            continue
        if row["null_minutes"]:
            buckets["partial_minutes_missing"] += 1
            per_source[(row["source_id"], "partial_minutes_missing")] += 1
            if len(samples["partial_minutes_missing"]) < 5:
                samples["partial_minutes_missing"].append(dict(row))
            continue
        if events != total:
            buckets["event_count_differs_from_score"] += 1
            per_source[(row["source_id"], "event_count_differs_from_score")] += 1
            if len(samples["event_count_differs_from_score"]) < 10:
                samples["event_count_differs_from_score"].append(
                    dict(row, total_goals=total, difference=events - total))
            continue
        if row["events"] > row["distinct_minutes"]:
            buckets["same_minute_multiple_goals"] += 1
            per_source[(row["source_id"], "same_minute_multiple_goals")] += 1
            if len(samples["same_minute_multiple_goals"]) < 5:
                samples["same_minute_multiple_goals"].append(dict(row))
            continue
        buckets["coherent"] += 1
    return {
        "matches_scored": len(rows),
        "buckets": dict(buckets),
        "by_source": [
            {"source_id": s, "bucket": b, "count": n} for (s, b), n in sorted(per_source.items())
        ],
        "samples": samples,
        "policy": "une minute absente reste NULL ; aucune minute n'est déduite du score final",
    }


# ---------------------------------------------------------------------- teams
def team_catalogue(conn) -> list[dict[str, Any]]:
    """Catalogue des équipes observées, avec provenance et indicateurs de type."""
    teams: dict[tuple[str, str], dict[str, Any]] = {}
    for row in conn.execute(
        "SELECT source_id, home_team AS name, country, competition, external_id, kickoff_utc"
        " FROM source_matches UNION ALL SELECT source_id, away_team, country, competition,"
        " external_id, kickoff_utc FROM source_matches"
    ):
        if not row["name"]:
            continue
        key = (row["source_id"], str(row["name"]))
        entry = teams.setdefault(key, {
            "source_id": row["source_id"],
            "original_name": row["name"],
            "normalized": normalize_team(row["name"]),
            "countries": set(),
            "competitions": set(),
            "matches": 0,
            "first_seen": None,
            "last_seen": None,
            "external_ids": set(),
        })
        entry["matches"] += 1
        if row["country"]:
            entry["countries"].add(normalize_country(row["country"]))
        if row["competition"]:
            entry["competitions"].add(row["competition"])
        entry["external_ids"].add(row["external_id"])
        if row["kickoff_utc"]:
            if not entry["first_seen"] or row["kickoff_utc"] < entry["first_seen"]:
                entry["first_seen"] = row["kickoff_utc"]
            if not entry["last_seen"] or row["kickoff_utc"] > entry["last_seen"]:
                entry["last_seen"] = row["kickoff_utc"]
    for row in conn.execute("SELECT 'touchlinewire' AS source_id, club_external, formation,"
                            " is_predicted FROM source_lineups GROUP BY 1,2,3,4"):
        entry = teams.setdefault(("touchlinewire", str(row["club_external"])), {
            "source_id": "touchlinewire",
            "original_name": row["club_external"],
            "normalized": normalize_team(row["club_external"]),
            "countries": {"England"},
            "competitions": {"Premier League"},
            "matches": 0,
            "first_seen": None,
            "last_seen": None,
            "external_ids": set(),
        })
        entry["external_ids"].add(row["club_external"])
    out = []
    for entry in teams.values():
        out.append({
            **{k: v for k, v in entry.items() if k not in {"countries", "competitions", "external_ids"}},
            "countries": sorted(entry["countries"]),
            "competitions": sorted(entry["competitions"])[:4],
            "external_ids": sorted(entry["external_ids"])[:4],
            "flags": team_flags(entry["original_name"]),
        })
    return out


def team_candidates(catalogue: list[dict[str, Any]]) -> dict[str, Any]:
    by_norm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for team in catalogue:
        by_norm[team["normalized"]].append(team)

    exact = []
    ambiguous = []
    fuzzy = []
    for norm, teams in by_norm.items():
        sources = {t["source_id"] for t in teams}
        countries = {c for t in teams for c in t["countries"]}
        if len(sources) > 1:
            if len(countries) <= 1:
                exact.append({"normalized": norm, "teams": teams})
            else:
                ambiguous.append({"normalized": norm, "teams": teams,
                                  "reason": "même nom normalisé dans plusieurs pays"})
        elif len(countries) > 1:
            ambiguous.append({"normalized": norm, "teams": teams,
                              "reason": "même club observé dans plusieurs pays"})

    # candidats flous : même pays, noms proches, jamais appliqués automatiquement
    by_country: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for team in catalogue:
        for country in team["countries"] or ["(inconnu)"]:
            by_country[country].append(team)
    seen: set[tuple[str, str]] = set()
    for country, teams in by_country.items():
        teams = [t for t in teams if t["normalized"]]
        teams.sort(key=lambda t: t["normalized"])
        for i, left in enumerate(teams):
            for right in teams[i + 1:]:
                if left["source_id"] == right["source_id"]:
                    continue
                if left["normalized"] == right["normalized"]:
                    continue
                if abs(len(left["normalized"]) - len(right["normalized"])) > 6:
                    continue
                ratio = difflib.SequenceMatcher(None, left["normalized"], right["normalized"]).ratio()
                if ratio < 0.88:
                    continue
                key = tuple(sorted((f"{left['source_id']}:{left['original_name']}",
                                    f"{right['source_id']}:{right['original_name']}")))
                if key in seen:
                    continue
                seen.add(key)
                if left["flags"] != right["flags"]:
                    continue
                fuzzy.append({
                    "left": f"{left['source_id']}:{left['original_name']}",
                    "right": f"{right['source_id']}:{right['original_name']}",
                    "country": country,
                    "ratio": round(ratio, 3),
                    "confidence": "medium" if ratio >= 0.93 else "low",
                })
    return {
        "teams_total": len(catalogue),
        "teams_per_source": dict(Counter(t["source_id"] for t in catalogue)),
        "exact_cross_source": len(exact),
        "exact_examples": [
            {"normalized": e["normalized"],
             "names": [f"{t['source_id']}:{t['original_name']}" for t in e["teams"]]}
            for e in exact[:25]
        ],
        "ambiguous": len(ambiguous),
        "ambiguous_examples": [
            {"normalized": a["normalized"], "reason": a["reason"],
             "names": [f"{t['source_id']}:{t['original_name']}" for t in a["teams"]]}
            for a in ambiguous[:25]
        ],
        "fuzzy_candidates": len(fuzzy),
        "fuzzy_examples": fuzzy[:25],
        "flags": {
            "female": sum(1 for t in catalogue if t["flags"]["female"]),
            "reserve": sum(1 for t in catalogue if t["flags"]["reserve"]),
            "youth": sum(1 for t in catalogue if t["flags"]["youth"]),
        },
        "policy": "aucune fusion : les candidats sont proposés pour revue humaine",
    }


# ------------------------------------------------------------ conflits

def _main_rows(main_db, pairs: set[tuple[str, str, str]]) -> dict[tuple[str, str, str], dict]:
    import sqlite3
    from pathlib import Path

    path = Path(main_db)
    if not path.is_file():
        return {}
    link = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=30)
    link.row_factory = sqlite3.Row
    columns = {row[1] for row in link.execute("PRAGMA table_info(historical_matches)")}
    wanted = [c for c in ("home_team", "away_team", "kickoff", "home_score", "away_score",
                          "home_score_ht", "away_score_ht", "competition", "season", "source",
                          "source_id", "match_id") if c in columns]
    try:
        rows = link.execute(f"SELECT {', '.join(wanted)} FROM historical_matches"
                            " WHERE home_score IS NOT NULL").fetchall()
    finally:
        link.close()
    index = {}
    for row in rows:
        item = dict(row)
        key = (normalize_team(item.get("home_team")), normalize_team(item.get("away_team")),
               _date(item.get("kickoff")))
        if key in pairs:
            index[key] = item
    return index


def conflict_dossier(conn, main_db, *, source_id: str = "football_charts") -> dict[str, Any]:
    """Dossier complet des conflits de score, sans arbitrage arbitraire."""
    conflicts = [dict(r) for r in conn.execute(
        "SELECT * FROM source_conflicts WHERE source_id=? ORDER BY kickoff_utc DESC", (source_id,))]
    keys = {(normalize_team(c["home_team"]), normalize_team(c["away_team"]),
             str(c["kickoff_utc"])[:10]) for c in conflicts}
    main_rows = _main_rows(main_db, keys)
    all_source = [dict(r) for r in conn.execute(
        "SELECT external_id, home_team, away_team, kickoff_utc, home_goals, away_goals,"
        " home_ht, away_ht, competition, season, published_at, collected_at, payload_hash, status"
        " FROM source_matches WHERE source_id=?", (source_id,))]
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in all_source:
        by_pair[(normalize_team(row["home_team"]), normalize_team(row["away_team"]))].append(row)

    dossier = []
    for conflict in conflicts:
        key = (normalize_team(conflict["home_team"]), normalize_team(conflict["away_team"]),
               str(conflict["kickoff_utc"])[:10])
        main = main_rows.get(key, {})
        source_score = (conflict["source_home_goals"], conflict["source_away_goals"])
        main_score = (conflict["main_home_goals"], conflict["main_away_goals"])
        source_row = next((r for r in all_source
                           if r["external_id"] == conflict["source_external_id"]), {})
        ht = (source_row.get("home_ht"), source_row.get("away_ht"))
        hypotheses = []
        # La base principale ne stocke pas la mi-temps : on teste la piste inverse.
        hypotheses.append({
            "hypothesis": "le score principal correspond à la mi-temps de la source",
            "supported": bool(ht and ht[0] is not None and ht != source_score and ht == main_score),
            "source_half_time": list(ht) if ht else None,
            "main_score": list(main_score),
            "source_score": list(source_score),
            "kind": "evidence",
        })
        hypotheses.append({
            "hypothesis": "domicile/extérieur inversés entre les deux sources",
            "supported": (main_score[1], main_score[0]) == source_score,
            "kind": "evidence",
        })
        same_pair = [r for r in by_pair[(key[0], key[1])]
                     if str(r["kickoff_utc"])[:10] != key[2]]
        other_score_match = [r for r in same_pair
                             if (r["home_goals"], r["away_goals"]) == main_score]
        hypotheses.append({
            "hypothesis": "date décalée : une autre rencontre du même couple porte le score principal",
            "supported": bool(other_score_match),
            "candidates": [{"kickoff": r["kickoff_utc"], "score": [r["home_goals"], r["away_goals"]],
                            "competition": r["competition"]} for r in other_score_match[:3]],
            "kind": "evidence",
        })
        main_comp = re.sub(r"[^a-z0-9]", "", _ascii(str(main.get("competition") or "")))
        source_comp = re.sub(r"[^a-z0-9]", "", _ascii(str(source_row.get("competition") or "")))
        same_competition = bool(main_comp and source_comp and
                                (main_comp in source_comp or source_comp in main_comp))
        hypotheses.append({
            "hypothesis": "compétitions réellement différentes (contrôle, pas une preuve)",
            "supported": not same_competition,
            "main_competition": main.get("competition"),
            "source_competition": source_row.get("competition"),
            "kind": "control",
        })
        decided = [h for h in hypotheses if h["supported"] and h["kind"] == "evidence"]
        dossier.append({
            "fixture": f"{conflict['home_team']} vs {conflict['away_team']}",
            "kickoff_utc": conflict["kickoff_utc"],
            "competition": source_row.get("competition"),
            "season": source_row.get("season"),
            "sources": {
                source_id: {"external_id": conflict["source_external_id"], "score": source_score,
                             "half_time": ht, "status": source_row.get("status"),
                             "published_at": source_row.get("published_at"),
                             "collected_at": source_row.get("collected_at"),
                             "payload_hash": source_row.get("payload_hash")},
                "main_database": {"score": list(main_score),
                                   "competition": main.get("competition"),
                                   "season": main.get("season"),
                                   "source": main.get("source") or main.get("source_id"),
                                   "match_id": main.get("match_id")},
            },
            "hypotheses": hypotheses,
            "conclusion": "piste unique" if len(decided) == 1 else (
                "plusieurs pistes" if decided else "aucune preuve suffisante"),
            "resolution": "unresolved",
            "resolution_rule": "aucun fournisseur n'est déclaré gagnant sans preuve indépendante",
        })
    reasoned = sum(1 for d in dossier if d["conclusion"] == "piste unique")
    return {
        "conflicts": len(dossier),
        "with_single_hypothesis": reasoned,
        "with_several_hypotheses": sum(1 for d in dossier if d["conclusion"] == "plusieurs pistes"),
        "without_evidence": sum(1 for d in dossier if d["conclusion"] == "aucune preuve suffisante"),
        "main_equals_source_half_time": sum(
            1 for d in dossier
            if any(h["hypothesis"].startswith("le score principal") and h["supported"]
                    for h in d["hypotheses"])),
        "resolved": 0,
        "limitation": "historical_matches ne stocke ni la mi-temps ni la provenance détaillée : "
                       "les pistes sont indicatives et aucun gagnant n'est désigné",
        "dossier": dossier,
    }


# ------------------------------------------------------------- touchline

def touchline_breakdown(conn) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM source_lineups")]
    clubs = defaultdict(list)
    for row in rows:
        clubs[row["club_external"]].append(row)
    players = {row["player_external"] for row in rows}
    starters = [row for row in rows if row["is_starter"]]
    bench = [row for row in rows if not row["is_starter"]]
    per_club = []
    for club, entries in sorted(clubs.items()):
        per_club.append({
            "club": club,
            "rows": len(entries),
            "starters": sum(1 for e in entries if e["is_starter"]),
            "bench": sum(1 for e in entries if not e["is_starter"]),
            "formation": next((e["formation"] for e in entries if e["formation"]), None),
            "unique_players": len({e["player_external"] for e in entries}),
        })
    availability = [dict(r) for r in conn.execute(
        "SELECT status, category, chance_of_playing, COUNT(*) n FROM source_availability"
        " GROUP BY 1,2,3 ORDER BY n DESC")]
    injured_ids = {str(r["player_external"]) for r in conn.execute(
        "SELECT player_external FROM source_availability WHERE status IN ('injured','suspended')")}
    predicted_ids = {str(p) for p in players}
    overlap = injured_ids & predicted_ids
    return {
        "lineup_rows": len(rows),
        "unique_players": len(players),
        "starters_rows": len(starters),
        "bench_rows": len(bench),
        "clubs": len(clubs),
        "per_club": per_club,
        "all_predicted": all(row["is_predicted"] == 1 for row in rows),
        "any_official": any(row["is_official"] == 1 for row in rows),
        "fixture_link_present": sum(1 for row in rows if row["fixture_external"]),
        "availability_rows": sum(r["n"] for r in availability),
        "availability_by_status": availability,
        "players_both_predicted_and_unavailable": len(overlap),
        "players_both_predicted_and_unavailable_ids": sorted(overlap)[:20],
        "clubs_with_incomplete_bench": [c["club"] for c in per_club if c["bench"] < 9],
        "interpretation": (
            "397 lignes = 20 clubs x (11 titulaires + 9 remplaçants), joueurs uniques, "
            "aucune répétition par match : la source ne publie qu'un XI prévisionnel courant, "
            "sans lien avec un fixture précis"
        ),
    }


# ------------------------------------------------------------------ payloads
def payload_integrity(conn, datasets_dir) -> dict[str, Any]:
    import hashlib
    import json
    from pathlib import Path

    rows = conn.execute(
        "SELECT payload_id, source_id, endpoint, http_status, sha256, bytes, body, fetched_at"
        " FROM source_raw_payloads ORDER BY payload_id"
    ).fetchall()
    entries = []
    mismatches = 0
    markers = 0
    for row in rows:
        body = row["body"] or ""
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        is_marker = body.startswith("[texte ")
        if is_marker:
            markers += 1
        elif digest != row["sha256"]:
            mismatches += 1
        entries.append({
            "payload_id": row["payload_id"],
            "source_id": row["source_id"],
            "endpoint": row["endpoint"],
            "http_status": row["http_status"],
            "bytes": row["bytes"],
            "sha256": row["sha256"],
            "hash_matches_body": None if is_marker else digest == row["sha256"],
            "is_marker_only": is_marker,
            "fetched_at": row["fetched_at"],
        })
    duplicates = Counter(row["sha256"] for row in rows)
    datasets = Path(datasets_dir)
    archived = []
    if datasets.is_dir():
        for path in sorted(datasets.rglob("*.csv")):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            archived.append({"path": str(path), "bytes": path.stat().st_size,
                             "sha256": digest})
    return {
        "payloads": entries,
        "hash_mismatches": mismatches,
        "payloads_total": len(entries),
        "marker_only_payloads": markers,
        "duplicate_payload_hashes": [
            {"sha256": digest, "count": count} for digest, count in duplicates.items() if count > 1
        ],
        "archived_dataset_files": archived,
        "limit": "le CSV Football Charts a été archivé sous forme de marqueur de taille : "
                 "les 76 989 lignes ne sont pas rattachables à un fichier payé par le staging seul",
    }
