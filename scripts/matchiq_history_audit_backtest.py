from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from backend.app.prediction_engine import (
    InsufficientHistoryError,
    _competition_family,
    _score,
    build_pre_match_prediction,
)
from backend.app.historical_quality_audit import (
    canonical_team as shared_canonical_team,
)

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get(
    "MATCHIQ_DB_PATH", ROOT / "backend" / "matchiq.sqlite3"
)).expanduser().resolve()


def parse_datetime(value):
    if value is None:
        return None

    raw = str(value).strip()
    if not raw:
        return None

    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None

    date_only = len(raw) <= 10 and "T" not in raw and " " not in raw

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    return dt, date_only


def normalize_team(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def metric_summary(rows):
    if not rows:
        return {
            "n": 0,
            "model_accuracy": None,
            "baseline_accuracy": None,
            "model_brier": None,
            "baseline_brier": None,
            "model_log_loss": None,
            "baseline_log_loss": None,
        }

    def avg(field):
        vals = [r[field] for r in rows if r.get(field) is not None]
        return round(sum(vals) / len(vals), 6) if vals else None

    return {
        "n": len(rows),
        "model_accuracy": avg("model_correct"),
        "baseline_accuracy": avg("baseline_correct"),
        "model_brier": avg("model_brier"),
        "baseline_brier": avg("baseline_brier"),
        "model_log_loss": avg("model_log_loss"),
        "baseline_log_loss": avg("baseline_log_loss"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--days", type=int, default=365,
        help="Fenêtre chronologique de test en jours (défaut : 365).",
    )
    args = parser.parse_args()

    if args.days < 30 or args.days > 1825:
        raise SystemExit("--days doit être compris entre 30 et 1825.")

    print("=== MATCHIQ : AUDIT HISTORIQUE ET BACKTEST WALK-FORWARD ===", flush=True)
    print("Base :", DB, flush=True)
    print("Fenêtre de test :", args.days, "jours", flush=True)
    print("Les données et la base de production resteront intactes.", flush=True)

    if not DB.is_file():
        raise SystemExit(f"Base absente : {DB}")

    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        table_names = {
            r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

        if "historical_matches" not in table_names:
            raise SystemExit("Table historical_matches absente.")

        raw_rows = [
            dict(r) for r in conn.execute("""
                SELECT id, competition, home_team, away_team, kickoff,
                       home_score, away_score, data_source
                FROM historical_matches
                WHERE home_score IS NOT NULL AND away_score IS NOT NULL
            """)
        ]

    now = datetime.now(timezone.utc)
    rejected_date = 0
    rejected_score = 0
    future_scored = 0
    grouped = defaultdict(list)

    # Contrôle de qualité : normaliser les dates et scores, puis regrouper
    # les doublons probables par compétition, date et équipes.
    for row in raw_rows:
        parsed = parse_datetime(row.get("kickoff"))
        if parsed is None:
            rejected_date += 1
            continue

        kickoff, date_only = parsed
        home_score = _score(row.get("home_score"))
        away_score = _score(row.get("away_score"))

        if home_score is None or away_score is None:
            rejected_score += 1
            continue

        if kickoff > now:
            future_scored += 1
            continue

        competition = str(row.get("competition") or "").strip()

        if not competition:
            rejected_score += 1
            continue

        family = _competition_family(competition)
        home = normalize_team(
            shared_canonical_team(row.get("home_team"), family)
            or row.get("home_team")
        )
        away = normalize_team(
            shared_canonical_team(row.get("away_team"), family)
            or row.get("away_team")
        )

        if not home or not away or home == away:
            rejected_score += 1
            continue
        signature = (
            family,
            kickoff.date().isoformat(),
            home,
            away,
        )

        clean_row = {
            "id": row.get("id"),
            "competition": competition,
            "family": family,
            "home_team": str(row["home_team"]).strip(),
            "away_team": str(row["away_team"]).strip(),
            "home_key": home,
            "away_key": away,
            "kickoff_dt": kickoff,
            "kickoff": kickoff.isoformat(),
            "date_only": date_only,
            "home_score": home_score,
            "away_score": away_score,
            "data_source": row.get("data_source") or "unknown",
        }
        grouped[signature].append(clean_row)

    clean = []
    duplicate_groups = 0
    conflicting_groups = 0

    # Si deux sources donnent le même résultat, on ne compte le match qu'une
    # fois. Si elles sont en désaccord sur le score, on exclut le groupe.
    for signature, versions in grouped.items():
        unique_scores = {
            (r["home_score"], r["away_score"]) for r in versions
        }

        if len(versions) > 1:
            duplicate_groups += 1

        if len(unique_scores) > 1:
            conflicting_groups += 1
            continue

        versions.sort(key=lambda r: (
            r["data_source"] not in ("openligadb", "openfootball"),
            r["id"] or "",
        ))
        clean.append(versions[0])

    clean.sort(key=lambda r: (r["kickoff_dt"], r["id"] or ""))

    if not clean:
        raise SystemExit("Aucun résultat historique valide après contrôle qualité.")

    print("\n=== 1. CONTRÔLE QUALITÉ ===", flush=True)
    from backend.app.historical_quality_audit import print_historical_quality_audit as _matchiq_print_corrected_quality_audit
    _matchiq_print_corrected_quality_audit()
    pass  # métrique remplacée par audit alias-aware: Lignes historiques brutes avec score
    pass  # métrique remplacée par audit alias-aware: Matchs uniques retenus
    pass  # métrique remplacée par audit alias-aware: Groupes de doublons probables
    pass  # métrique remplacée par audit alias-aware: Groupes en conflit de score exclus
    pass  # métrique remplacée par audit alias-aware: Dates invalides
    pass  # métrique remplacée par audit alias-aware: Lignes avec équipes/score invalides
    pass  # métrique remplacée par audit alias-aware: Matchs avec score datés dans le futur exclus
    pass  # métrique remplacée par audit alias-aware: Période retenue

    by_family = defaultdict(list)
    team_counts = defaultdict(Counter)

    for row in clean:
        family = row["family"]
        by_family[family].append(row)
        team_counts[family][row["home_key"]] += 1
        team_counts[family][row["away_key"]] += 1

    coverage = []
    for family, rows in sorted(
        by_family.items(), key=lambda item: len(item[1]), reverse=True
    ):
        appearances = team_counts[family]
        low_5 = sum(n < 5 for n in appearances.values())
        low_10 = sum(n < 10 for n in appearances.values())
        item = {
            "family": family,
            "matches": len(rows),
            "teams": len(appearances),
            "first_date": min(r["kickoff_dt"] for r in rows).date().isoformat(),
            "last_date": max(r["kickoff_dt"] for r in rows).date().isoformat(),
            "teams_under_5_matches": low_5,
            "teams_under_10_matches": low_10,
        }
        coverage.append(item)

    # Use the same alias-aware audit metrics shown in section 1.
    # The historical SQLite database is opened read-only by this audit.
    from backend.app.historical_quality_audit import audit_historical_database

    coverage_audit = audit_historical_database()
    per_family_audit = coverage_audit["per_family"]

    print("\n=== 2. COUVERTURE CORRIGÉE PAR COMPÉTITION (ALIAS NORMALISÉS) ===", flush=True)
    print("Famille | lignes éligibles | matchs distincts estimés | équipes normalisées | première date | dernière date")
    for family, values in sorted(
        per_family_audit.items(), key=lambda item: item[1]["rows"], reverse=True
    ):
        print(
            f"{family} | {values['rows']} | {values['estimated_unique_matches']} | "
            f"{values['normalized_teams']} | {values['first_date']} | {values['last_date']}"
        )

    print(
        "\nNote : les anciens compteurs ‘équipes <5 matchs’ ne sont pas affichés, "
        "car ils reposaient sur un comptage différent des alias de clubs.\n",
        flush=True,
    )

    latest = max(row["kickoff_dt"] for row in clean)
    cutoff = latest - timedelta(days=args.days)

    test_rows = [
        row for row in clean
        if cutoff <= row["kickoff_dt"] <= latest
    ]

    print("\n=== 3. BACKTEST CHRONOLOGIQUE ===", flush=True)
    print("Début fenêtre :", cutoff.date())
    print("Fin fenêtre :", latest.date())
    print("Matchs candidats :", len(test_rows))
    print("Chaque prédiction reçoit uniquement les résultats antérieurs au coup d'envoi.")
    print("Le modèle testé reste expérimental et non calibré.", flush=True)

    predictions = []
    skipped = Counter()
    tested_by_family = Counter()

    # L'échantillon est chronologique. Les résultats futurs ne sont jamais
    # transmis à l'appel de prédiction de chaque match.
    for i, target in enumerate(test_rows, 1):
        target_dt = target["kickoff_dt"]
        family = target["family"]

        if i == 1 or i % 100 == 0:
            print(
                f"Progression : {i}/{len(test_rows)} candidats, "
                f"{len(predictions)} prédictions réussies",
                flush=True,
            )

        historical_before = []
        family_prior = []

        # L'algorithme ne conserve que cette famille de compétition.
        # En indexant cette famille, on évite de réanalyser toutes les ligues
        # pour chaque rencontre testée.
        for row in by_family.get(family, []):
            if row["kickoff_dt"] >= target_dt:
                break
            if row["date_only"] and row["kickoff_dt"].date() == target_dt.date():
                continue

            history_row = {
                "id": row["id"],
                "competition": row["competition"],
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "kickoff": row["kickoff"],
                "home_score": row["home_score"],
                "away_score": row["away_score"],
                "data_source": row["data_source"],
            }
            historical_before.append(history_row)

            if row["home_score"] > row["away_score"]:
                outcome = "home_win"
            elif row["home_score"] == row["away_score"]:
                outcome = "draw"
            else:
                outcome = "away_win"
            family_prior.append(outcome)

        # Le moteur impose déjà un minimum historique ; le contrôler ici
        # évite des exceptions inutiles.
        if len(family_prior) < 20:
            skipped["historique_insuffisant"] += 1
            continue

        prediction_match = {
            "id": target["id"],
            "competition": target["competition"],
            "home_team": target["home_team"],
            "away_team": target["away_team"],
            "kickoff": target["kickoff"],
            "home_score": None,
            "away_score": None,
            "data_source": target["data_source"],
        }

        try:
            output = build_pre_match_prediction(
                prediction_match, historical_before
            )
        except InsufficientHistoryError:
            skipped["historique_insuffisant"] += 1
            continue
        except Exception as exc:
            skipped[f"erreur_{type(exc).__name__}"] += 1
            continue

        probs_map = output.get("market_probabilities") or {}
        keys = ("home_win", "draw", "away_win")
        probs = [float(probs_map.get(k, 0.0)) for k in keys]

        if (
            any(not math.isfinite(p) or p < 0 or p > 1 for p in probs)
            or abs(sum(probs) - 1) > 0.02
        ):
            skipped["probabilites_invalides"] += 1
            continue

        actual_score = (target["home_score"], target["away_score"])
        if actual_score[0] > actual_score[1]:
            actual = 0
            actual_name = "home_win"
        elif actual_score[0] == actual_score[1]:
            actual = 1
            actual_name = "draw"
        else:
            actual = 2
            actual_name = "away_win"

        # Référence naïve de fréquence historique, avec lissage de Laplace.
        prior_counts = Counter(family_prior)
        denom = len(family_prior) + 3
        baseline = [
            (prior_counts["home_win"] + 1) / denom,
            (prior_counts["draw"] + 1) / denom,
            (prior_counts["away_win"] + 1) / denom,
        ]

        actual_vector = [0, 0, 0]
        actual_vector[actual] = 1

        model_brier = sum(
            (probs[j] - actual_vector[j]) ** 2 for j in range(3)
        )
        baseline_brier = sum(
            (baseline[j] - actual_vector[j]) ** 2 for j in range(3)
        )

        eps = 1e-15
        model_logloss = -math.log(max(eps, probs[actual]))
        baseline_logloss = -math.log(max(eps, baseline[actual]))

        row = {
            "date": target_dt.date().isoformat(),
            "match_id": target["id"],
            "competition": target["competition"],
            "family": family,
            "home_team": target["home_team"],
            "away_team": target["away_team"],
            "actual_score": f"{actual_score[0]}-{actual_score[1]}",
            "actual_outcome": actual_name,
            "historical_matches_before_kickoff": len(family_prior),
            "p_home": probs[0],
            "p_draw": probs[1],
            "p_away": probs[2],
            "baseline_p_home": baseline[0],
            "baseline_p_draw": baseline[1],
            "baseline_p_away": baseline[2],
            "model_correct": int(max(range(3), key=lambda j: probs[j]) == actual),
            "baseline_correct": int(max(range(3), key=lambda j: baseline[j]) == actual),
            "model_brier": model_brier,
            "baseline_brier": baseline_brier,
            "model_log_loss": model_logloss,
            "baseline_log_loss": baseline_logloss,
        }
        predictions.append(row)
        tested_by_family[family] += 1

    overall = metric_summary(predictions)
    per_family = {
        family: metric_summary(
            [r for r in predictions if r["family"] == family]
        )
        for family in sorted(tested_by_family)
    }

    print("\n=== 4. RÉSULTATS DU BACKTEST ===", flush=True)
    print("Prédictions évaluées :", overall["n"])
    print("Candidats ignorés :", dict(skipped))
    print("Accuracy modèle :", overall["model_accuracy"])
    print("Accuracy référence :", overall["baseline_accuracy"])
    print("Brier modèle (plus bas = mieux) :", overall["model_brier"])
    print("Brier référence :", overall["baseline_brier"])
    print("Log loss modèle (plus bas = mieux) :", overall["model_log_loss"])
    print("Log loss référence :", overall["baseline_log_loss"])

    print("\nPar famille de compétition :", flush=True)
    for family, metrics in sorted(
        per_family.items(), key=lambda item: item[1]["n"], reverse=True
    ):
        note = "échantillon faible" if metrics["n"] < 30 else "échantillon >= 30"
        print(
            f"{family} | n={metrics['n']} | "
            f"acc={metrics['model_accuracy']} | "
            f"base={metrics['baseline_accuracy']} | "
            f"Brier={metrics['model_brier']} | "
            f"base Brier={metrics['baseline_brier']} | {note}"
        )

    # Enregistrement des livrables hors de la base de production.
    out_dir = ROOT / "reports" / (
        "matchiq_backtest_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    out_dir.mkdir(parents=True, exist_ok=False)

    with (out_dir / "predictions.csv").open(
        "w", newline="", encoding="utf-8-sig"
    ) as f:
        fields = list(predictions[0].keys()) if predictions else [
            "date", "match_id", "competition", "family", "home_team",
            "away_team", "actual_score", "actual_outcome",
            "historical_matches_before_kickoff", "p_home", "p_draw", "p_away",
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(predictions)

    summary = {
        "database": str(DB),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "test_days": args.days,
        "test_start": cutoff.date().isoformat(),
        "test_end": latest.date().isoformat(),
        "raw_completed_rows": len(raw_rows),
        "unique_matches_after_deduplication": len(clean),
        "duplicate_groups": duplicate_groups,
        "conflicting_groups_excluded": conflicting_groups,
        "invalid_dates_excluded": rejected_date,
        "invalid_rows_excluded": rejected_score,
        "future_scored_rows_excluded": future_scored,
        "coverage": coverage,
        "backtest": overall,
        "backtest_by_family": per_family,
        "skipped": dict(skipped),
        "limitations": [
            "Le score seul ne représente pas une statistique sportive avancée.",
            "Les probabilités du moteur ne sont pas calibrées.",
            "Le backtest reflète la qualité et les biais résiduels de la base locale.",
            "Les cotes historiques manquent ; aucun rendement financier n'est évalué.",
            "Les métriques par compétition avec moins de 30 cas sont très incertaines.",
        ],
    }

    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    md = [
        "# MatchIQ — audit historique et backtest walk-forward",
        "",
        f"- Base : `{DB}`",
        f"- Fenêtre de test : {cutoff.date()} au {latest.date()}",
        f"- Lignes historiques brutes : {len(raw_rows)}",
        f"- Matchs uniques retenus : {len(clean)}",
        f"- Groupes de doublons probables : {duplicate_groups}",
        f"- Groupes en conflit exclus : {conflicting_groups}",
        "",
        "## Couverture par compétition",
        "",
        "| Famille | Matchs | Équipes | Première date | Dernière date | Équipes <5 matchs |",
        "|---|---:|---:|---|---|---:|",
    ]

    for c in coverage:
        md.append(
            f"| {c['family']} | {c['matches']} | {c['teams']} | "
            f"{c['first_date']} | {c['last_date']} | "
            f"{c['teams_under_5_matches']} |"
        )

    md += [
        "",
        "## Résultats walk-forward",
        "",
        f"- Prédictions évaluées : {overall['n']}",
        f"- Accuracy du modèle : {overall['model_accuracy']}",
        f"- Accuracy de la référence : {overall['baseline_accuracy']}",
        f"- Brier modèle (plus bas = mieux) : {overall['model_brier']}",
        f"- Brier référence : {overall['baseline_brier']}",
        f"- Log loss modèle (plus bas = mieux) : {overall['model_log_loss']}",
        f"- Log loss référence : {overall['baseline_log_loss']}",
        "",
        "| Famille | n | Accuracy modèle | Accuracy référence | Brier modèle | Brier référence |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    for fam, m in sorted(per_family.items(), key=lambda x: -x[1]["n"]):
        md.append(
            f"| {fam} | {m['n']} | {m['model_accuracy']} | "
            f"{m['baseline_accuracy']} | {m['model_brier']} | "
            f"{m['baseline_brier']} |"
        )

    md += [
        "",
        "## Limites",
        "",
        "- Modèle expérimental, non calibré.",
        "- Les scores historiques ne remplacent pas les xG, tirs, compositions ou blessures.",
        "- Aucun rendement financier n'est calculé faute de cotes historiques.",
        "- Les familles avec peu de tests ne permettent pas de conclusion robuste.",
        "",
        "Le backtest utilise uniquement des résultats antérieurs à chaque coup d'envoi.",
    ]

    (out_dir / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print("\n=== 5. RAPPORTS ENREGISTRÉS ===", flush=True)
    print("Dossier :", out_dir)
    print("Résumé :", out_dir / "summary.json")
    print("Rapport lisible :", out_dir / "report.md")
    print("Prédictions détaillées :", out_dir / "predictions.csv")
    print("\nBase SQLite ouverte en lecture seule ; aucune API externe appelée.", flush=True)


if __name__ == "__main__":
    main()
