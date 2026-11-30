"""Deterministic reporting helpers for MatchIQ Analyste IA.

No sports facts are inferred from team names. Probability estimates are only
returned when the user explicitly supplies expected-goal parameters.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional


def make_source_label(match: dict[str, Any]) -> str:
    source = str(match.get("data_source") or "unknown").lower()
    if source == "demo":
        return "Données fictives de démonstration"
    if source == "openligadb":
        return "OpenLigaDB (calendrier/résultat ; pas de cotes ni de statistiques joueurs)"
    return f"Source : {source}"


def build_report(
    match: dict[str, Any],
    *,
    depth: str = "expert",
    behavior: str = "explain",
    prediction: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    source = make_source_label(match)
    is_demo = str(match.get("data_source", "demo")).lower() == "demo"
    report_lines: list[str] = [
        f"RAPPORT MATCHIQ ANALYSTE IA — {depth.upper()}",
        "=" * 54,
        f"Match : {match.get('home_team', 'Équipe domicile')} — {match.get('away_team', 'Équipe extérieure')}",
        f"Compétition : {match.get('competition') or 'Non renseignée'}",
        f"Coup d'envoi : {match.get('kickoff') or 'Non renseigné'}",
        f"Origine : {source}",
        f"Rapport généré : {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "1. CONTEXTE ET QUALITÉ DES DONNÉES",
    ]
    if is_demo:
        report_lines.append("Cette rencontre est une donnée de démonstration. Elle ne représente pas une rencontre vérifiée.")
    elif str(match.get("data_source", "")).lower() == "openligadb":
        report_lines.append("Les informations de match proviennent d'OpenLigaDB. Cette source ne fournit pas, via cet import, de cotes bookmaker ni un profil statistique complet des joueurs.")
    else:
        report_lines.append("La provenance doit être contrôlée avant toute analyse sportive.")

    score_home = match.get("home_score")
    score_away = match.get("away_score")
    if score_home is not None and score_away is not None:
        report_lines.append(f"Score enregistré : {score_home}–{score_away}. Vérifie le statut du résultat auprès de la source.")
    else:
        report_lines.append("Aucun score final n'est enregistré dans cette fiche.")

    report_lines.extend([
        "",
        "2. ANALYSE COLLECTIVE ET FORME RÉCENTE",
        "Indisponible : l'application ne dispose pas encore d'un historique statistique consolidé pour ces équipes (résultats récents contextualisés, tirs, xG, possession ou efficacité). Aucun classement des équipes n'est déduit de leur nom.",
        "",
        "3. ANALYSE TACTIQUE",
        "Indisponible avec les seules données de cette fiche : il faudrait des statistiques d'événements, des compositions ou des données vidéo observables. Toute hypothèse tactique non étayée serait spéculative.",
        "",
        "4. JOUEURS ET DISPONIBILITÉS",
        "Indisponible : aucun effectif, temps de jeu, xG/xA individuel, blessure ou suspension vérifiée n'est connecté. MatchIQ ne les invente pas.",
        "",
        "5. MARCHÉS ET VALEUR ESTIMÉE",
    ])

    markets_available: list[dict[str, Any]] = []
    if prediction:
        report_lines.append("Simulation Poisson exploratoire calculée à partir des paramètres saisis manuellement. Ces paramètres ne sont pas appris à partir des équipes et ne constituent pas une prédiction sportive validée.")
        for key, label in (("home_win", "Victoire domicile"), ("draw", "Match nul"), ("away_win", "Victoire extérieure"),
                           ("double_chance_1x", "Double chance domicile ou nul"),
                           ("double_chance_x2", "Double chance nul ou extérieur"),
                           ("over_1_5", "Plus de 1,5 but"), ("over_2_5", "Plus de 2,5 buts"),
                           ("under_2_5", "Moins de 2,5 buts"), ("btts_yes", "Les deux équipes marquent : oui"),
                           ("btts_no", "Les deux équipes marquent : non")):
            value = prediction.get("market_probabilities", {}).get(key)
            if value is not None:
                markets_available.append({"market": key, "label": label, "probability": value, "probability_percent": round(value * 100, 2)})
                report_lines.append(f"- {label} : {value * 100:.1f} % (simulation, non validée)")
    else:
        report_lines.append("Aucune probabilité de marché n'est calculée : il manque des paramètres de buts attendus validés par des données. Les valeurs par défaut ne sont pas assimilées à des données d'équipe.")

    report_lines.append("Cotes bookmaker : indisponibles. Aucune value bet réelle ne peut être classée sans cote datée et comparable.")
    if behavior == "rank":
        report_lines.append("Classement argumenté : impossible pour l'instant, faute de cotes réelles vérifiées. Les marchés calculés ci-dessus ne sont pas classés en valeur sans prix de marché.")
    else:
        report_lines.append("Mode expliquer et comparer : les probabilités éventuelles sont exposées sans désigner automatiquement une option préférable.")

    report_lines.extend([
        "",
        "6. RISQUES ET LIMITES",
        "- Un backtest historique exploratoire a été exécuté ; le modèle reste non calibré et ce bilan ne valide pas ses performances futures.",
        "- Les paramètres de buts attendus saisis par l'utilisateur sont des hypothèses, pas des observations.",
        "- Les cotes, compositions, blessures et statistiques de joueurs ne sont pas connectées à ce rapport.",
        "- Une probabilité n'est jamais une garantie de résultat.",
    ])

    if depth == "maximum":
        report_lines.extend([
            "",
            "7. COMPARAISONS HISTORIQUES ET SCÉNARIOS",
            "Comparaisons historiques : échantillon non disponible, donc aucune tendance historique n'est affirmée.",
            "Scénarios : il est possible de simuler des hypothèses de buts attendus différentes, mais elles resteront des scénarios mathématiques, pas des évaluations d'absences ou de tactiques tant que ces données ne sont pas disponibles.",
            "",
            "8. ÉVALUATION ET PROCHAINES DONNÉES NÉCESSAIRES",
            "Pour améliorer ce rapport, importer un historique de résultats autorisé, récupérer des statistiques fiables par équipe, puis ajouter des données joueurs et des cotes horodatées depuis des fournisseurs autorisés. Tester ensuite la calibration sur une période distincte.",
        ])

    return {
        "match": match,
        "depth": depth,
        "behavior": behavior,
        "source_label": source,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_quality": "demo" if is_demo else ("partial" if not prediction else "partial_with_manual_scenario"),
        "statistics_available": False,
        "player_statistics_available": False,
        "real_odds_available": False,
        "prediction": prediction,
        "markets": markets_available,
        "report_text": "\n".join(report_lines),
        "limitations": [
            "Pas de statistiques consolidées récentes pour les équipes.",
            "Pas de statistiques individuelles ni de composition vérifiée.",
            "Pas de cotes bookmaker connectées.",
            "Modèle non calibré ; le backtest historique disponible reste exploratoire et ne constitue pas une validation indépendante.",
        ],
    }


def deterministic_chat_reply(message: str, report: dict[str, Any], behavior: str) -> str:
    """Honest no-LLM fallback; never invents match data."""
    q = message.lower()
    match = report.get("match", {})
    home = match.get("home_team", "l'équipe à domicile")
    away = match.get("away_team", "l'équipe à l'extérieur")

    if "analyse" in q and any(term in q for term in ("match", "structur", "complète", "complete")):
        auto = report.get("pre_match_analysis") or {}
        model = auto.get("model") if isinstance(auto, dict) else None
        lines = [f"Analyse factuelle de {home} — {away} (mode déterministe, sans LLM)."]

        def counted(value, singular, plural):
            return f"{value} {singular if value == 1 else plural}"

        if isinstance(model, dict):
            for side, label in (("home_team_form", "Domicile"), ("away_team_form", "Extérieur")):
                form = model.get(side) or {}
                sequence = str(form.get("form") or "").upper()
                counts = form.get("record_counts") or {
                    "wins": sequence.count("W"),
                    "draws": sequence.count("D"),
                    "losses": sequence.count("L"),
                    "matches_counted": len(sequence),
                }
                if form.get("form"):
                    lines.append(
                        f"{label} : forme {form.get('form')} ; "
                        f"{counted(counts.get('wins', '?'), 'victoire', 'victoires')}, "
                        f"{counted(counts.get('draws', '?'), 'nul', 'nuls')}, "
                        f"{counted(counts.get('losses', '?'), 'défaite', 'défaites')} "
                        f"sur {counts.get('matches_counted', '?')} matchs ; "
                        f"buts pour/contre moyens {form.get('goals_for_avg', '?')} / {form.get('goals_against_avg', '?')}."
                    )
        probabilities = auto.get("market_probabilities") if isinstance(auto, dict) else None
        if isinstance(probabilities, dict):
            lines.append(
                "Probabilités du modèle non calibré : "
                f"domicile {probabilities.get('home_win', 0) * 100:.1f} %, "
                f"nul {probabilities.get('draw', 0) * 100:.1f} %, "
                f"extérieur {probabilities.get('away_win', 0) * 100:.1f} %."
            )
        context = report.get("unified_context") or {}
        fusion = context.get("fusion") or {}
        xi = fusion.get("xi") or {}
        if context.get("mode") == "individual_collective" and xi:
            for side, label in (("home", "Domicile"), ("away", "Extérieur")):
                players = (xi.get(side) or {}).get("xi_probable") or []
                if players:
                    lines.append(
                        f"{label}, XI probable (jamais une composition officielle) : "
                        + ", ".join(str(p.get("name")) for p in players[:11]) + "."
                    )
        coverage = context.get("coverage") or {}
        lines.append(
            "Données manquantes : compositions officielles, blessures, suspensions, cotes réelles et statistiques tactiques "
            "(possession, pressing, fautes). "
            f"Couverture : {coverage.get('players_with_contribution', 0)} joueur(s), "
            f"{coverage.get('lineups', 0)} composition(s), {coverage.get('availability', 0)} disponibilité(s). "
            "Aucun pari n'est recommandé sans cote réelle datée."
        )
        return " ".join(lines)
    if any(term in q for term in ("tactique", "pressing", "milieu", "défense", "defense", "transition")):
        return (
            f"Je ne peux pas décrire de façon fiable le plan tactique de {home} ou {away} avec les données actuellement connectées. "
            "Il manque des événements de match, des compositions et des indicateurs collectifs. Je peux expliquer les indicateurs à examiner, "
            "mais attribuer ici un système ou une faiblesse précise serait spéculatif."
        )
    if any(term in q for term in ("joueur", "attaquant", "buteur", "bless", "suspend", "passe décisive", "xg", "xa")):
        context = report.get("unified_context") or {}
        fusion = context.get("fusion") or {}
        xi = fusion.get("xi") or {}
        if context.get("mode") == "individual_collective" and xi:
            lines = [
                "Des statistiques individuelles FPL sont disponibles, mais aucune composition officielle, "
                "blessure ou suspension vérifiée n'est connectée. Le XI ci-dessous est probable, pas officiel.",
            ]
            for side, label in (("home", "Domicile"), ("away", "Extérieur")):
                players = (xi.get(side) or {}).get("xi_probable") or []
                if players:
                    lines.append(
                        f"{label} : " + ", ".join(
                            f"{p.get('name')} ({p.get('position')}, {p.get('minutes')} min)"
                            for p in players[:11]
                        ) + "."
                    )
            coverage = context.get("coverage") or {}
            lines.append(
                f"Couverture : {coverage.get('players_with_contribution', 0)} joueur(s) avec contribution, "
                f"{coverage.get('lineups', 0)} composition(s) officielle(s), "
                f"{coverage.get('availability', 0)} disponibilité(s) vérifiée(s)."
            )
            return " ".join(lines)
        return (
            "Les statistiques individuelles, minutes jouées, compositions et disponibilités ne sont pas connectées. "
            "Je ne vais pas inventer de joueur, de blessure ou de statistique. Pour comparer les joueurs, MatchIQ doit d'abord recevoir "
            "des données sourcées et datées, comparables en poste et en temps de jeu."
        )
    if any(term in q for term in ("cote", "value", "pari", "marché", "marches", "marchés", "rentable", "class")):
        if behavior == "rank":
            return (
                "Je ne peux pas établir un classement de valeur fiable actuellement : aucune cote bookmaker réelle, horodatée et comparable n'est connectée. "
                "Même si une simulation donne une probabilité, la valeur attendue exige une cote de marché correspondante et une probabilité suffisamment justifiée. "
                "Conclusion actuelle : aucune opportunité ne peut être classée comme vérifiée."
            )
        return (
            "Je peux expliquer les marchés, mais je ne peux pas comparer des prix réels tant que les cotes ne sont pas connectées. "
            "Pour une cote décimale o et une probabilité estimée p, l'espérance théorique simplifiée est p × o − 1. "
            "Cette formule ne rend pas l'estimation fiable en elle-même et ne tient pas lieu de preuve de rentabilité."
        )
    if any(term in q for term in ("probabilité", "probabilite", "prédiction", "prediction", "score", "buts", "poisson")):
        auto = report.get("pre_match_analysis") or {}
        auto_probs = auto.get("market_probabilities") if isinstance(auto, dict) else None
        if isinstance(auto_probs, dict):
            return (
                "Le modèle pré-match expérimental donne : "
                f"domicile {auto_probs.get('home_win', 0) * 100:.1f} %, "
                f"nul {auto_probs.get('draw', 0) * 100:.1f} %, "
                f"extérieur {auto_probs.get('away_win', 0) * 100:.1f} %. "
                "Ces valeurs ne sont pas calibrées et ne constituent ni une garantie ni un pari recommandé."
            )
        if report.get("prediction"):
            probs = report["prediction"].get("market_probabilities", {})
            return (
                "Le rapport contient une simulation basée sur les buts attendus saisis manuellement, pas sur une forme réelle des équipes. "
                f"Victoire domicile : {probs.get('home_win', 0) * 100:.1f} %, nul : {probs.get('draw', 0) * 100:.1f} %, "
                f"victoire extérieure : {probs.get('away_win', 0) * 100:.1f} %. Ces pourcentages décrivent uniquement cette hypothèse mathématique "
                "et ne doivent pas être lus comme des probabilités validées pour le match."
            )
        return (
            "Aucune probabilité de résultat fiable n'est calculée pour ce match : les valeurs de buts attendus ne sont pas issues de statistiques vérifiées. "
            "Tu peux saisir deux hypothèses dans le rapport pour explorer le modèle Poisson, mais le résultat restera un scénario, pas une prédiction validée."
        )
    return (
        f"Je suis en mode statistique sans LLM pour le moment. Le match sélectionné est {home} — {away}. "
        "Je peux expliquer la méthode et signaler les données manquantes, mais pas créer des statistiques réelles à partir des noms des équipes. "
        "Consulte le rapport ci-dessus : il détaille les données disponibles, les limites et les calculs éventuellement effectués."
    )
