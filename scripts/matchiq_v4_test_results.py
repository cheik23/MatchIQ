"""Construit reports/matchiq_v4/test_results.json à partir du JUnit réel.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_test_results --junit /tmp/junit_matchiq.xml
"""
from __future__ import annotations

import argparse
import json
import platform
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BROWSER_CHECKS = [
    {"parcours": "Initialisation", "resultat": "VALIDÉ", "detail": "KPI 4 433 matchs / 1 089 à venir / 10 compétitions, statut « MATCHIQ · CALENDRIER CONNECTÉ », aucun message console, tous les appels HTTP 2xx."},
    {"parcours": "Dashboard", "resultat": "VALIDÉ", "detail": "Cartes KPI, formes, prochains matchs et simulateur rendus sans erreur."},
    {"parcours": "Match Center", "resultat": "VALIDÉ", "detail": "1 089 cartes de rencontres, filtres et sélection fonctionnels."},
    {"parcours": "Analyse avancée", "resultat": "VALIDÉ", "detail": "Brighton–Newcastle : λ 1,633 / 1,422, 1 640 résultats, sommes 1X2/DC/BTTS = 1, queue 1,57e-6, mention odds_missing."},
    {"parcours": "Panneau « Contexte, limites & décision »", "resultat": "CORRIGÉ", "detail": "Panneau vide au premier essai (JS manquant puis caractères d'échappement littéraux) ; après correction, mode, décision odds_missing, explications, limites, absences et versions s'affichent."},
    {"parcours": "Betting Intelligence", "resultat": "VALIDÉ", "detail": "Clic réel sur l'onglet : 8 rencontres évaluées, 2 candidats valeur, 0 à surveiller, 4 sans sélection ; première requête froide 15,3 s (cache ensuite 19 ms)."},
    {"parcours": "Cotes & Value", "resultat": "VALIDÉ", "detail": "Comparateur et messages d'abstention affichés ; aucune value autorisée sans cote fraîche et calibration validée."},
    {"parcours": "Paris simulés", "resultat": "VALIDÉ", "detail": "Solde virtuel 1 000 €, ROI N/D, sélecteur de matchs alimenté, export CSV présent."},
    {"parcours": "Laboratoire", "resultat": "VALIDÉ", "detail": "Scénario Poisson λ 0,266574 / 4,69 : 0,4 % / 2 % / 97,6 % et scores exacts cohérents."},
    {"parcours": "Analyste IA", "resultat": "VALIDÉ", "detail": "Question envoyée sur Sassuolo–Napoli, réponse qwen3:14b rendue (≈60 s, repli déterministe à 45 s de timeout)."},
    {"parcours": "Intelligence unifiée", "resultat": "VALIDÉ", "detail": "782 joueurs avec minutes, 674 avec xG, 1 contexte individuel, 10 collectifs ; route pré-match refusée à 409 après coup d'envoi."},
    {"parcours": "Classements", "resultat": "VALIDÉ", "detail": "Repli officiel : Ligue 1 18 lignes, source API-Football, observation < 24 h."},
    {"parcours": "Tactique & joueurs", "resultat": "VALIDÉ", "detail": "Classement des joueurs : 25 lignes, Haaland 1er (979 min, 71,7 %, fiabilité 54,7 %)."},
    {"parcours": "Sources / santé des données", "resultat": "VALIDÉ", "detail": "Carte santé : 4 433 rencontres, 31 885 lignes joueurs, 1 915 vérifiées, 12 scores futurs en quarantaine, 45 conflits ouverts, statut CRITICAL expliqué."},
    {"parcours": "Classement des joueurs (état d'erreur)", "resultat": "PARTIELLEMENT VALIDÉ", "detail": "Message d'erreur corrigé (lecture de as_of et filtre minutes) mais non rejoué dans un état d'échec réseau."},
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--junit", default="/tmp/junit_matchiq.xml")
    parser.add_argument("--output", default="reports/matchiq_v4/test_results.json")
    args = parser.parse_args()

    tree = ET.parse(args.junit)
    suites = tree.getroot().iter("testsuite")
    totals = Counter()
    per_file: dict[str, Counter] = {}
    failures: list[dict] = []
    for suite in suites:
        name = suite.get("name") or "unknown"
        counts = Counter(
            tests=int(suite.get("tests") or 0),
            failures=int(suite.get("failures") or 0),
            errors=int(suite.get("errors") or 0),
            skipped=int(suite.get("skipped") or 0),
        )
        totals.update(counts)
        per_file[name] = per_file.get(name, Counter()) + counts
        for case in suite.iter("testcase"):
            for tag in ("failure", "error"):
                node = case.find(tag)
                if node is not None:
                    failures.append({
                        "test": f"{case.get('classname')}::{case.get('name')}",
                        "kind": tag,
                        "message": (node.get("message") or "")[:400],
                    })

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "command": "PYTHONPATH=. .venv/bin/python -m pytest backend/tests -q -p no:cacheprovider --junitxml=/tmp/junit_matchiq.xml",
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "database": "backend/matchiq.sqlite3",
        },
        "totals": {
            "tests": totals["tests"],
            "passed": totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"],
            "failures": totals["failures"],
            "errors": totals["errors"],
            "skipped": totals["skipped"],
        },
        "suites": {name: dict(counts) for name, counts in sorted(per_file.items())},
        "failures": failures,
        "browser_checks": BROWSER_CHECKS,
        "not_tested": [
            "Aucun parcours n'a été rejoué sur mobile ou avec un lecteur d'écran.",
            "Les appels réseau externes (API-Football, StrikerAPI) n'ont pas été rejoués : quota journalier épuisé.",
            "La concurrence (deux onglets, deux utilisateurs) n'a pas été testée.",
        ],
        "limitations": [
            "Les tests navigateur sont des vérifications manuelles via l'API de prévisualisation, pas une suite E2E automatisée.",
            "Un seul environnement : WSL/Ubuntu, Chromium local, base SQLite locale.",
        ],
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": args.output, "totals": report["totals"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
