"""Premier moteur statistique pré-match de MatchIQ.

Utilise exclusivement les résultats terminés de la table historical_matches.
Les probabilités sont exploratoires et ne sont pas présentées comme calibrées.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
import math
import re
import threading
import unicodedata
from typing import Any


class InsufficientHistoryError(ValueError):
    """Historique incompatible ou insuffisant pour analyser ce match."""


@lru_cache(maxsize=131072)
def _text_key_cached(raw: str) -> str:
    """Normalisation mémoïsée : même entrée, même sortie, aucun état.

    Le premier calcul des recommandations appelait cette normalisation plus de
    88 000 fois pour huit rencontres, avec un très faible nombre de valeurs
    distinctes (équipes, compétitions). Le cache ne change pas le résultat.
    """
    text = raw.replace("ß", "ss").lower()
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    ignored = {
        "fc", "cf", "afc", "sc", "sv", "vfb", "ssv",
        "football", "club", "fk",
    }
    key = " ".join(token for token in text.split() if token not in ignored)
    aliases = {
        "paris sg": "paris saint germain",
        "paris st germain": "paris saint germain",
        "psg": "paris saint germain",
        # Variantes vérifiées dans l'historique brésilien importé.
        "ec bahia": "bahia",
        "esporte bahia": "bahia",
        "esporte clube bahia": "bahia",
        # Alias vérifiés dans les historiques importés.
        "grenoble foot 38": "grenoble",
        "tsv eintracht braunschweig": "eintracht braunschweig",
        "real sociedad ii": "real sociedad b",
        "us cremonese": "cremonese",
    }
    return aliases.get(key, key)


def _text_key(value: Any) -> str:
    return _text_key_cached(str(value or ""))


@lru_cache(maxsize=8192)
def _competition_family_cached(value: str) -> str:
    """Normalise les alias connus sans fusionner pays, divisions ou coupes."""
    # Garder le sigle AFC avant _text_key, qui le retire des tokens.
    raw_competition = unicodedata.normalize(
        "NFKD", str(value or "").replace("ß", "ss").lower()
    )
    raw_competition = raw_competition.encode(
        "ascii", "ignore"
    ).decode("ascii")
    raw_competition = re.sub(
        r"[^a-z0-9]+", " ", raw_competition
    )
    is_afc_competition = bool(
        re.search(r"\bafc\b", raw_competition)
    )

    name = _text_key(value)
    # _text_key transforme les séparateurs de saison en espaces.
    name = re.sub(
        r"\b(?:19|20)\d{2}(?:\s+(?:\d{2}|(?:19|20)\d{2}))?\b",
        " ",
        name,
    )
    name = " ".join(name.split())
    if not name:
        return "competition unknown"

    def has(*phrases: str) -> bool:
        return any(phrase in name for phrase in phrases)

    def word(*tokens: str) -> bool:
        return any(
            re.search(rf"\b{re.escape(token)}\b", name)
            for token in tokens
        )

    is_europe = word("europe")
    is_germany = word("germany", "allemagne", "deutschland", "german", "deutsch")
    is_austria = word("austria", "autriche", "autrichienne", "autrichien", "osterreich")
    is_england = word("england", "angleterre", "english", "anglais", "anglaise")
    is_spain = word("spain", "espagne", "spanish", "espagnole", "espanola")
    is_france = word("france", "french", "francais", "francaise")
    is_italy = word("italy", "italia", "italie", "italian", "italien", "italiana")
    is_brazil = (
        word("brazil", "brasil", "bresil")
        or has("brasileirao", "campeonato brasileiro")
    )
    is_netherlands = (
        word("netherlands", "holland", "nederland")
        or "pays bas" in name
    )
    is_portugal = word("portugal") or has("primeira liga", "liga portugal")
    is_belgium = word("belgium", "belgique", "belgian", "belge", "belges")
    is_scotland = word("scotland", "ecosse", "ecossais", "ecossaise")
    is_turkey = word("turkey", "turquie", "turkish", "turque")
    is_greece = word("greece", "grece", "greek", "grecque")
    is_denmark = word("denmark", "danemark", "danish", "danoise")
    is_norway = word("norway", "norvege", "norwegian", "norvegienne")
    is_sweden = word("sweden", "suede", "swedish", "suedoise")
    is_switzerland = word("switzerland", "suisse", "swiss")
    is_czech = word("czech", "tchequie", "tcheque", "czechia")
    is_hungary = word("hungary", "hongrie", "hungarian", "hongroise")
    is_croatia = word("croatia", "croatie", "croatian", "croate")
    is_poland = word("poland", "pologne", "polish", "polonaise")
    is_romania = word("romania", "roumanie", "romanian", "roumaine")
    is_serbia = word("serbia", "serbie", "serbian", "serbe")
    is_ukraine = word("ukraine", "ukrainian", "ukrainienne")
    is_argentina = word("argentina", "argentine", "argentinian")
    is_mexico = word("mexico", "mexique", "mexican", "mexicaine")
    is_usa = word("usa", "united states", "etats unis", "american")
    is_japan = word("japan", "japon", "japanese", "japonaise")
    is_china = word("china", "chine", "chinese", "chinoise")
    is_saudi = word("saudi", "saoudite", "arabie")
    is_australia = word("australia", "australie", "australian", "australienne")

    # MATCHIQ_COMPETITION_GUARDS_V1
    # Les compétitions AFC sont identifiées avant la suppression
    # éventuelle du sigle AFC par _text_key().
    if is_afc_competition and "champions league" in name:
        if word("women", "woman"):
            return "afc champions league women"
        if word("elite"):
            return "afc champions league elite"
        if word("two"):
            return "afc champions league two"
        return "afc champions league"

    # Compétitions continentales non-UEFA.
    if has("agcff gulf champions league"):
        return "agcff gulf champions league"
    if has("caf champions league"):
        return "caf champions league"
    if has("concacaf champions league"):
        return "concacaf champions league"
    if has("conmebol champions league"):
        return "conmebol champions league"

    # Séparer les compétitions de jeunes et de réserve
    # avant toute règle générique de championnat ou de coupe.
    is_youth_competition = bool(
        re.search(
            r"\b(?:u\s*[- ]?\s*(?:17|18|19|20|21|23)"
            r"|under\s*(?:17|18|19|20|21|23))\b",
            name,
        )
    ) or word(
        "youth", "junior", "juniores", "reserve",
        "reserves", "reservas", "primavera", "juvenil",
    )

    if is_youth_competition:
        return name

    # Les compétitions féminines ne doivent pas emprunter
    # l'historique des compétitions masculines.
    is_women_competition = word(
        "women", "womens", "woman", "frauen", "feminine",
        "feminin", "femenil", "femenina", "feminino",
    )

    if "frauen" in name and "bundesliga" in name:
        return "germany women bundesliga"

    if is_women_competition:
        if (
            "champions league" in name
            and (word("uefa") or is_europe)
        ):
            return "uefa champions league women"
        return f"women competition: {name}"

    # Une coupe de la Premier League n'est pas le championnat.
    if "premier league cup" in name:
        return name

    # Les coupes italiennes de Serie C/D restent isolées.
    if (
        has("coppa italia", "coupe d italie")
        and word("serie c", "serie d")
    ):
        return name

    # Contexte géographique non français, utile pour les homonymes.
    foreign_ligue_context = word(
        "algeria", "algerie", "tunisia", "tunisie",
        "burkina", "congo", "ivory", "cote",
        "guatemala", "senegal", "nigeria", "ghana",
        "morocco", "maroc", "cameroon", "cameroun",
        "mali", "benin", "togo", "gabon", "niger",
        "chad", "tchad", "madagascar", "egypt", "egypte",
        "brazil", "brasil", "argentina", "argentine",
        "mexico", "mexique", "japan", "japon",
        "china", "chine", "saudi", "arabie",
        "australia", "australie", "usa",
    )

    # Coupes et tournois continentaux : jamais fusionnés avec un championnat.
    if has("copa libertadores"):
        return "south america copa libertadores"
    if has("conference league", "europa conference", "ligue conference"):
        return "uefa conference league"
    if has("europa league", "ligue europa"):
        return "uefa europa league"
    if has("champions league", "ligue des champions"):
        if word("international") and not word("uefa"):
            return name
        if foreign_ligue_context:
            return name
        return "uefa champions league"
    if "nations league" in name:
        if re.search(r"\bnations league a\b", name):
            return "uefa nations league a"
        if re.search(r"\bnations league b\b", name):
            return "uefa nations league b"
        return "uefa nations league"

    if has("copa del rey", "coupe du roi"):
        return "spain copa del rey"
    if has("coupe de france"):
        return "france coupe de france"
    if has("dfb pokal"):
        return "germany dfb pokal"
    if has("coppa italia", "coupe d italie"):
        return "italy coppa italia"
    if has("fa cup") and (is_england or is_europe):
        return "england fa cup"

    # Allemagne : les trois niveaux restent distincts de l'Autriche.
    if "frauen" in name and "bundesliga" in name:
        return "germany women bundesliga"

    if has("2 bundesliga", "zweite bundesliga", "2 fussball bundesliga"):
        return "austria 2 bundesliga" if is_austria else "germany 2 bundesliga"

    if "1 fussball bundesliga" in name:
        return "germany bundesliga"

    # OpenLigaDB utilise « 3. Fußball-Bundesliga » pour la 3. Liga allemande.
    if "3 fussball bundesliga" in name:
        return "germany 3 liga"

    if "3 liga" in name and (is_germany or is_europe or name.startswith("3 liga")):
        return "germany 3 liga"

    if "bundesliga" in name:
        if is_austria:
            return "austria bundesliga"
        if is_germany or is_europe:
            return "germany bundesliga"
        return f"bundesliga country unspecified: {name}"

    # Arabie saoudite et Ukraine avant la règle générique de Premier League.
    if is_saudi and has("pro league"):
        return "saudi pro league"
    if is_ukraine and has("premier league"):
        return "ukraine premier league"

    # Angleterre : compétition identifiée explicitement, ou alias ESPN connu.
    if has("premier league"):
        if is_england or is_europe:
            return "england premier league"
        return f"premier league country unspecified: {name}"

    if has("concacaf caribbean championship"):
        return "concacaf caribbean club championship"

    if has("championship"):
        if is_england:
            return "england championship"
        return f"championship country unspecified: {name}"

    if has("league one"):
        if is_england:
            return "england league one"
        return f"league one country unspecified: {name}"

    # MATCHIQ_COMPETITION_GUARDS_V2
    # Les divisions RFEF espagnoles sont distinctes de La Liga.
    if is_spain and (
        "rfef" in name or "federacion" in name
    ):
        group = re.search(r"\b(?:group|grupo)\s*(\d+)\b", name)
        suffix = f" group {group.group(1)}" if group else ""

        if word("primera"):
            return "spain primera rfef" + suffix
        if word("segunda"):
            return "spain segunda rfef" + suffix
        if word("tercera"):
            return "spain tercera rfef" + suffix
        return f"spain rfef: {name}"

    # Espagne : Segunda/L aLiga 2 doit être testé avant La Liga.
    if has("laliga 2", "segunda division"):
        if is_spain or is_europe or has("laliga 2"):
            return "spain la liga 2"
        return f"segunda division country unspecified: {name}"

    if re.search(r"\b(?:la\s+liga|laliga)\b", name):
        return "spain la liga"

    if has("primera division") and (is_spain or is_europe):
        return "spain la liga"

    # France : Ligue 1 et Ligue 2 ne doivent jamais partager le même historique.
    if "ligue 2" in name:
        if is_france or is_europe or not foreign_ligue_context:
            return "france ligue 2"
        return name

    if "ligue 1" in name:
        if is_france or is_europe or not foreign_ligue_context:
            return "france ligue 1"
        return name

    # Brésil avant l'alias générique Serie A, puis Italie.
    if is_brazil and has("serie b"):
        return "brazil serie b"
    if is_brazil and (
        has("serie a", "campeonato brasileiro", "brasileirao")
    ):
        return "brazil serie a"

    if has("serie a"):
        if is_italy or is_europe:
            return "italy serie a"
        return f"serie a country unspecified: {name}"

    if has("serie b"):
        if is_italy or is_europe:
            return "italy serie b"
        return f"serie b country unspecified: {name}"

    # Autres championnats explicitement présents dans les sources de MatchIQ.
    if has("eredivisie"):
        return "netherlands eredivisie"
    if has("eerste divisie"):
        if is_netherlands or is_europe:
            return "netherlands eerste divisie"
        return name
    if has("primeira liga", "liga portugal"):
        return "portugal primeira liga"
    if is_belgium and has("challenger pro league"):
        return "belgium challenger pro league"
    if has("pro league belge") or (is_belgium and has("pro league")):
        return "belgium pro league"
    if has("premiership") and is_scotland:
        return "scotland premiership"
    if has("super lig", "superlig") and is_turkey:
        return "turkey super lig"
    # Grèce : séparer explicitement Super League 1 et Super League 2.
    # La Super League sans numéro reste une famille distincte.
    if (
        re.search(r"\b(?:greece|grece|greek|grecque)\b", raw_competition)
        and "super league" in raw_competition
    ):
        greek_tier = re.search(
            r"\bsuper league\s*([12])\b",
            raw_competition,
        )
        if greek_tier:
            return f"greece super league {greek_tier.group(1)}"

        return "greece super league"

    if has("super league") and is_switzerland:
        return "switzerland super league"
    if has("superligaen") or (has("superliga") and is_denmark):
        return "denmark superliga"
    if has("eliteserien") or (is_norway and has("premier league")):
        return "norway eliteserien"
    if has("allsvenskan"):
        return "sweden allsvenskan"
    if has("first league") and is_czech:
        return "czech first league"
    # Hongrie : identification depuis le libellé original.
    # NB I, NB II et chaque groupe NB III restent indépendants.
    if re.search(r"\b(?:hungary|hongrie|hungarian|hongroise)\b", raw_competition):
        nb_match = re.search(
            r"\bnb\s*(iii|ii|i|3|2|1)\b",
            raw_competition,
        )
        if nb_match:
            tier_map = {
                "1": "i", "i": "i",
                "2": "ii", "ii": "ii",
                "3": "iii", "iii": "iii",
            }
            tier = tier_map[nb_match.group(1)]

            if tier == "iii":
                remainder = raw_competition[nb_match.end():]
                group_match = re.search(
                    r"\b(north\s*east|north\s*west|south\s*east|south\s*west)\b",
                    remainder,
                )
                if group_match:
                    group = re.sub(r"\s+", "", group_match.group(1))
                    return f"hungary nb iii {group}"

            return f"hungary nb {tier}"

    if has("hnl") and is_croatia:
        return "croatia hnl"
    if has("ekstraklasa"):
        return "poland ekstraklasa"
    if is_romania and re.search(r"\bliga\s+iii\b", name):
        series = re.search(r"\b(?:serie|seria)\s*(\d+)\b", name)
        if series:
            return f"romania liga iii serie {series.group(1)}"
        return "romania liga iii"
    if is_romania and re.search(r"\bliga\s+ii\b", name):
        return "romania liga ii"
    if is_romania and re.search(r"\bliga\s+i\b", name):
        return "romania liga i"
    if has("superliga") and is_serbia:
        return "serbia superliga"
    if is_argentina and has("liga profesional", "primera division"):
        return "argentina primera division"
    if is_mexico and has("liga mx"):
        return "mexico liga mx"
    if is_usa and has("mls"):
        return "usa mls"
    if has("mls") and is_europe:
        return "usa mls"
    if is_japan and has("j league", "j1 league"):
        return "japan j1 league"
    if is_china and has("super league"):
        return "china super league"
    if is_australia and has("a league men"):
        return "australia a league men"

    # Une compétition non reconnue reste isolée au lieu d'emprunter
    # silencieusement l'historique d'une autre ligue.
    return name


def _competition_family(value: Any) -> str:
    """Normalise une compétition en réutilisant le résultat en cache."""
    return _competition_family_cached(str(value or ""))

@lru_cache(maxsize=131072)
def _date_cached(raw: str) -> datetime | None:
    try:
        result = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _date(value: Any) -> datetime | None:
    """Analyse de date mémoïsée (les mêmes horodatages sont relus par rencontre)."""
    return _date_cached(str(value or ""))


def _historical_row_precedes_target(
    historical_value: Any,
    target_value: Any,
) -> bool:
    """Vérifie qu'un résultat historique est certainement antérieur au match.

    Une date seule est interprétée comme un jour UTC sans heure connue.
    Elle n'est donc utilisable que pour un match cible d'un jour UTC ultérieur.
    Les horodatages précis sont comparés en UTC à la seconde.
    """
    target = _date(target_value)
    if target is None:
        return False

    raw = str(historical_value or "").strip()

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            historical_day = date.fromisoformat(raw)
        except ValueError:
            return False
        return historical_day < target.date()

    historical = _date(raw)
    return historical is not None and historical < target



def _score(value: Any) -> int | None:
    try:
        score = int(value)
        return score if score >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _poisson(k: int, lam: float) -> float:
    if k < 0:
        return 0.0
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def _weighted_context(
    team_key: str,
    side: str,
    history: list[dict[str, Any]],
    target_date: datetime,
    league_goal_mean: float,
    prior_matches: float = 5.0,
) -> dict[str, Any]:
    """Smoothed average of goals for/against in the team's home/away matches."""
    candidates = []
    for row in history:
        home_key = _text_key(row.get("home_team"))
        away_key = _text_key(row.get("away_team"))
        home_score = _score(row.get("home_score"))
        away_score = _score(row.get("away_score"))
        kickoff = _date(row.get("kickoff"))

        if home_score is None or away_score is None or kickoff is None:
            continue

        if side == "home" and home_key == team_key:
            gf, ga = home_score, away_score
        elif side == "away" and away_key == team_key:
            gf, ga = away_score, home_score
        else:
            continue

        candidates.append((kickoff, gf, ga))

    candidates.sort(key=lambda item: item[0], reverse=True)
    candidates = candidates[:10]

    weighted_for = 0.0
    weighted_against = 0.0
    weight_sum = 0.0
    for kickoff, gf, ga in candidates:
        age_days = max(0.0, (target_date - kickoff).total_seconds() / 86400.0)
        weight = 0.5 ** (age_days / 365.25)
        weighted_for += gf * weight
        weighted_against += ga * weight
        weight_sum += weight

    # Shrink toward the competition average when team samples are small.
    denominator = weight_sum + prior_matches
    goals_for = (
        weighted_for + prior_matches * league_goal_mean
    ) / denominator if denominator else league_goal_mean
    goals_against = (
        weighted_against + prior_matches * league_goal_mean
    ) / denominator if denominator else league_goal_mean

    return {
        "goals_for_avg": goals_for,
        "goals_against_avg": goals_against,
        "matches_used": len(candidates),
        "effective_weight": round(weight_sum, 2),
    }


def _recent_form(
    team_key: str,
    history: list[dict[str, Any]],
    target_date: datetime,
) -> dict[str, Any]:
    games = []
    for row in history:
        kickoff = _date(row.get("kickoff"))
        hs, aws = _score(row.get("home_score")), _score(row.get("away_score"))
        if kickoff is None or hs is None or aws is None or kickoff >= target_date:
            continue

        home_key, away_key = _text_key(row.get("home_team")), _text_key(row.get("away_team"))
        if home_key == team_key:
            gf, ga = hs, aws
        elif away_key == team_key:
            gf, ga = aws, hs
        else:
            continue
        games.append((kickoff, gf, ga))

    games.sort(key=lambda item: item[0], reverse=True)
    recent = games[:10]
    if not recent:
        return {
            "matches_used": 0,
            "form": "",
            "points_per_match": None,
            "goals_for_avg": None,
            "goals_against_avg": None,
        }

    sequence = []
    points = 0
    goals_for = 0
    goals_against = 0
    for _, gf, ga in recent:
        goals_for += gf
        goals_against += ga
        if gf > ga:
            sequence.append("W")
            points += 3
        elif gf == ga:
            sequence.append("D")
            points += 1
        else:
            sequence.append("L")

    n = len(recent)
    return {
        "matches_used": n,
        "form": "".join(sequence),
        "points_per_match": round(points / n, 2),
        "goals_for_avg": round(goals_for / n, 2),
        "goals_against_avg": round(goals_against / n, 2),
    }



def _score_distribution(home_lambda: float, away_lambda: float):
    """Distribution indépendante des scores 0-0 à 10-10, renormalisée."""
    home = [_poisson(k, home_lambda) for k in range(11)]
    away = [_poisson(k, away_lambda) for k in range(11)]
    grid = [
        (h, a, home[h] * away[a])
        for h in range(11) for a in range(11)
    ]
    total = sum(prob for _, _, prob in grid)
    if total <= 0:
        raise InsufficientHistoryError("Distribution des scores vide.")
    return [(h, a, prob / total) for h, a, prob in grid]


def _chance(grid, predicate):
    return sum(prob for h, a, prob in grid if predicate(h, a))


def _form_effect(points_per_match: float | None, league_points_per_match: float) -> float:
    """Effet borné de la forme récente sur log λ.

    La forme n'est plus décorative : elle entre dans le calcul. L'effet est
    plafonné à ±0,10 en log, soit environ ±10 % sur λ, afin qu'une série de
    résultats ne puisse pas dominer les forces structurelles.
    """
    if points_per_match is None:
        return 0.0
    delta = float(points_per_match) - float(league_points_per_match)
    return max(-0.10, min(0.10, 0.05 * delta))


def _probability_markets(home_lambda: float, away_lambda: float, rho: float = 0.0):
    """Délègue au module unique de marchés (Dixon-Coles + libellés).

    Un seul endroit produit la clé, le seuil et le libellé : le bug
    « Over 0,5 affiché comme Over 2,5 » ne peut plus se reproduire côté serveur.
    """
    from backend.app.v2.goals_model import market_probabilities

    probabilities, labels, grid = market_probabilities(home_lambda, away_lambda, rho)
    return probabilities, grid, labels


def _probability_markets_legacy(home_lambda: float, away_lambda: float):
    grid = _score_distribution(home_lambda, away_lambda)
    probability = lambda predicate: _chance(grid, predicate)

    result = {
        "home_win": probability(lambda h, a: h > a),
        "draw": probability(lambda h, a: h == a),
        "away_win": probability(lambda h, a: h < a),
        "double_chance_1x": probability(lambda h, a: h >= a),
        "double_chance_12": probability(lambda h, a: h != a),
        "double_chance_x2": probability(lambda h, a: h <= a),
        "btts_yes": probability(lambda h, a: h > 0 and a > 0),
        "btts_no": probability(lambda h, a: h == 0 or a == 0),
        "home_clean_sheet": probability(lambda h, a: a == 0),
        "away_clean_sheet": probability(lambda h, a: h == 0),
        "home_win_to_nil": probability(lambda h, a: h > a and a == 0),
        "away_win_to_nil": probability(lambda h, a: a > h and h == 0),
    }

    for threshold in (0, 1, 2, 3, 4):
        goals = threshold + 1
        suffix = f"{threshold}_5"
        result[f"over_{suffix}"] = probability(
            lambda h, a, n=goals: h + a >= n
        )
        result[f"under_{suffix}"] = probability(
            lambda h, a, n=goals: h + a < n
        )
        for side, getter in (
            ("home", lambda h, a: h),
            ("away", lambda h, a: a),
        ):
            result[f"{side}_goals_over_{suffix}"] = probability(
                lambda h, a, n=goals, g=getter: g(h, a) >= n
            )
            result[f"{side}_goals_under_{suffix}"] = probability(
                lambda h, a, n=goals, g=getter: g(h, a) < n
            )

    # Marges de victoire, calculées sur la distribution des scores.
    for margin in (1, 2):
        result[f"home_win_by_{margin}"] = probability(
            lambda h, a, m=margin: h - a == m
        )
        result[f"away_win_by_{margin}"] = probability(
            lambda h, a, m=margin: a - h == m
        )
    result["home_win_by_3_plus"] = probability(lambda h, a: h - a >= 3)
    result["away_win_by_3_plus"] = probability(lambda h, a: a - h >= 3)

    labels = {
        "home_win": "Victoire domicile",
        "draw": "Match nul",
        "away_win": "Victoire extérieure",
        "double_chance_1x": "Double chance 1N",
        "double_chance_12": "Pas de match nul (12)",
        "double_chance_x2": "Double chance N2",
        "btts_yes": "Les deux équipes marquent : oui",
        "btts_no": "Les deux équipes marquent : non",
        "home_clean_sheet": "Domicile garde sa cage inviolée",
        "away_clean_sheet": "Extérieur garde sa cage inviolée",
        "home_win_to_nil": "Victoire domicile sans encaisser",
        "away_win_to_nil": "Victoire extérieure sans encaisser",
        "home_win_by_1": "Domicile gagne par exactement 1 but",
        "home_win_by_2": "Domicile gagne par exactement 2 buts",
        "away_win_by_1": "Extérieur gagne par exactement 1 but",
        "away_win_by_2": "Extérieur gagne par exactement 2 buts",
        "home_win_by_3_plus": "Domicile gagne par 3 buts ou plus",
        "away_win_by_3_plus": "Extérieur gagne par 3 buts ou plus",
    }
    for threshold in (0, 1, 2, 3, 4):
        suffix = f"{threshold}_5"
        labels[f"over_{suffix}"] = f"Plus de {threshold + 0.5} buts"
        labels[f"under_{suffix}"] = f"Moins de {threshold + 0.5} buts"
        for side, name in (("home", "Domicile"), ("away", "Extérieur")):
            labels[f"{side}_goals_over_{suffix}"] = (
                f"{name} : plus de {threshold + 0.5} buts"
            )
            labels[f"{side}_goals_under_{suffix}"] = (
                f"{name} : moins de {threshold + 0.5} buts"
            )

    return result, grid, labels


def _handicap_outcomes(grid, line: float, side: str, asian: bool):
    """Probabilités de règlement pour un handicap sélectionné."""
    outcomes = {
        "win": 0.0, "half_win": 0.0, "push": 0.0,
        "half_loss": 0.0, "loss": 0.0,
    }

    def grade(diff, handicap):
        adjusted = diff + handicap
        if adjusted > 1e-9:
            return "win"
        if adjusted < -1e-9:
            return "loss"
        return "push"

    doubled = round(line * 2)
    is_half_line = abs(line * 2 - doubled) < 1e-8

    if is_half_line:
        component_lines = [line]
    else:
        lower = math.floor(line * 2) / 2
        component_lines = [lower, lower + 0.5]

    for home_goals, away_goals, p in grid:
        diff = (
            home_goals - away_goals
            if side == "home"
            else away_goals - home_goals
        )
        grades = [grade(diff, handicap) for handicap in component_lines]

        if not asian:
            result = grades[0]
            outcome = "win" if result == "win" else (
                "loss" if result == "loss" else "draw"
            )
            outcomes[outcome] = outcomes.get(outcome, 0.0) + p
            continue

        if len(grades) == 1:
            outcome = grades[0]
        elif grades.count("win") == 2:
            outcome = "win"
        elif grades.count("loss") == 2:
            outcome = "loss"
        elif grades.count("push") == 2:
            outcome = "push"
        elif "win" in grades and "push" in grades:
            outcome = "half_win"
        elif "loss" in grades and "push" in grades:
            outcome = "half_loss"
        else:
            outcome = "push"

        outcomes[outcome] += p

    return {key: round(value, 6) for key, value in outcomes.items()}


def _unsupported_markets():
    return [
        {
            "category": "mi_temps_et_ht_ft",
            "available": False,
            "markets": [
                "Résultat mi-temps", "Mi-temps/fin de match",
                "Mi-temps avec le plus de buts",
                "Équipe gagnante d'une ou des deux mi-temps",
                "Buts par mi-temps", "Les deux équipes marquent dans chaque mi-temps",
            ],
            "reason": "Le modèle actuel n'a pas de distribution de buts séparée par période.",
        },
        {
            "category": "buteurs",
            "available": False,
            "markets": [
                "Premier/dernier buteur", "Buteur à tout moment",
                "Doublé/triplé", "Scoreur par joueur",
            ],
            "reason": "Les compositions et les probabilités de but individuelles ne sont pas connectées.",
        },
        {
            "category": "evenements_speciaux",
            "available": False,
            "markets": [
                "Méthode du premier but", "Penalty oui/non",
                "Carton rouge oui/non", "But dans les 15 premières minutes",
            ],
            "reason": "Les modèles d'événements spéciaux et leur historique ne sont pas disponibles pour ce match.",
        },
        {
            "category": "statistiques_de_match",
            "available": False,
            "markets": [
                "Corners", "Cartons jaunes", "Tirs cadrés",
                "Possession", "Fautes et statistiques par joueur",
            ],
            "reason": "Les statistiques correspondantes ne sont pas présentes dans l'historique de scores utilisé par ce modèle.",
        },
    ]


def _market_catalog():
    return {
        "available": [
            "1N2", "Double chance", "BTTS",
            "Plus/Moins de buts du match", "Plus/Moins de buts par équipe",
            "Scores exacts les plus probables", "Marge de victoire",
            "Handicap européen", "Handicap asiatique",
            "Clean sheet", "Combinaisons calculées sur le même score",
        ],
        "unavailable": _unsupported_markets(),
        "caveat": (
            "La disponibilité mathématique d'un marché ne signifie pas qu'une cote "
            "est connue ou qu'un pari présente une valeur positive."
        ),
    }



# Cache de clés de résultats historiques pour les prédictions répétées.
# Les données de SQLite restent inchangées.
_MATCHIQ_HISTORICAL_DEDUP_KEY_CACHE = {}

def _dedupe_historical_rows(historical_rows, *, return_conflicts=False):
    """
    Déduplique les résultats identiques en mémoire et exclut les identités
    de match présentant plusieurs scores contradictoires.

    SQLite n'est jamais modifiée. Les lignes en conflit restent disponibles
    dans la base pour audit et résolution ultérieure.

    Avec return_conflicts=True, retourne (lignes, diagnostic).
    """
    import re
    import unicodedata
    from datetime import date as date_type
    from datetime import datetime

    if historical_rows is None:
        rows = []
    else:
        rows = list(historical_rows)

    def field(row, name):
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            return getattr(row, name, None)

    normalize_cache = {}

    def normalize(value):
        text = str(value or "")
        cached = normalize_cache.get(text)
        if cached is not None:
            return cached
        folded = unicodedata.normalize("NFKD", text)
        folded = "".join(c for c in folded if not unicodedata.combining(c))
        result = " ".join(re.findall(r"[a-z0-9]+", folded.casefold()))
        if len(normalize_cache) >= 50000:
            normalize_cache.clear()
        normalize_cache[text] = result
        return result

    from backend.app.historical_quality_audit import (
        canonical_team as shared_canonical_team,
    )

    canonical_cache = {}

    def canonical_team(value, family):
        cache_key = (family, str(value or ""))
        cached = canonical_cache.get(cache_key)
        if cached is not None:
            return cached
        key = normalize(value)
        resolved = shared_canonical_team(value, family)
        if resolved:
            result = normalize(resolved)
            canonical_cache[cache_key] = result
            return result

        # Repli de compatibilité pour les noms non reconnus.
        aliases = {
            "paris saint germain fc": "paris saint germain",
            "paris saint germain": "paris saint germain",
            "paris sg": "paris saint germain",
            "psg": "paris saint germain",
            "olympique de marseille": "marseille",
            "olympique marseille": "marseille",
            "marseille": "marseille",
            "om": "marseille",
        }
        result = aliases.get(key, key) if family in {
            "ligue 1", "france ligue 1"
        } else key
        canonical_cache[cache_key] = result
        return result

    def parse_day(value):
        if value is None:
            return None
        text = str(value).strip()
        try:
            return date_type.fromisoformat(text[:10]).isoformat()
        except ValueError:
            pass
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date().isoformat()
        except ValueError:
            return None

    def score_pair(row):
        try:
            home_score = int(field(row, "home_score"))
            away_score = int(field(row, "away_score"))
        except (TypeError, ValueError, OverflowError):
            return None

        if home_score < 0 or away_score < 0:
            return None
        return home_score, away_score

    def match_identity(row):
        competition = field(row, "competition")
        family = _competition_family(competition) if competition else None
        day = parse_day(field(row, "kickoff"))
        home = canonical_team(field(row, "home_team"), family)
        away = canonical_team(field(row, "away_team"), family)

        if not family or not day or not home or not away or home == away:
            return None

        return family, day, home, away

    # Étape 1 : identifier les rencontres ayant plusieurs scores distincts.
    identity_scores = {}
    row_identities = []

    row_keys = []
    for row in rows:
        identity = match_identity(row)
        scores = score_pair(row)
        row_identities.append(identity)
        row_keys.append((identity, scores))

        if identity is not None and scores is not None:
            signature = tuple(
                None if field(row, name) is None else str(field(row, name))
                for name in (
                    "competition", "kickoff", "home_team", "away_team",
                    "home_score", "away_score"
                )
            )
            if signature not in _MATCHIQ_HISTORICAL_DEDUP_KEY_CACHE:
                if len(_MATCHIQ_HISTORICAL_DEDUP_KEY_CACHE) >= 50000:
                    _MATCHIQ_HISTORICAL_DEDUP_KEY_CACHE.clear()
                _MATCHIQ_HISTORICAL_DEDUP_KEY_CACHE[signature] = (
                    None if identity is None or scores is None
                    else (*identity, *scores)
                )

        if identity is None or scores is None:
            continue
        identity_scores.setdefault(identity, set()).add(scores)

    conflicting_identities = {
        identity
        for identity, scores in identity_scores.items()
        if len(scores) > 1
    }

    conflicting_rows_excluded = sum(
        1 for identity in row_identities
        if identity in conflicting_identities
    )

    filtered_rows = [
        row for index, row in enumerate(rows)
        if row_identities[index] not in conflicting_identities
    ]

    conflict_info = {
        "raw_rows": len(rows),
        "conflicting_score_groups": len(conflicting_identities),
        "conflicting_rows_excluded": conflicting_rows_excluded,
    }

    # Étape 2 : dédoublonnage des résultats restants, sans mutation SQLite.
    # Les identités calculées à l'étape 1 sont réutilisées : aucun second
    # passage de normalisation n'est nécessaire.
    def match_key(row):
        cached = row_key_by_object.get(id(row))
        if cached is not None and cached[0] is not None and cached[-1] is not None:
            return cached
        identity = match_identity(row)
        scores = score_pair(row)
        if identity is None or scores is None:
            return None
        return (*identity, *scores)

    row_key_by_object = {
        id(row): key
        for row, key in zip(rows, row_keys)
    }

    def source_priority(row):
        source = normalize(field(row, "data_source"))
        if "openfootball" in source:
            return 0
        if "football data org" in source:
            return 1
        if "football data co uk" in source:
            return 2
        return 10

    order = []
    best = {}

    for index, row in enumerate(filtered_rows):
        key = match_key(row)

        if key is None:
            key = ("__unverified_row__", index)
            best[key] = row
            order.append(key)
            continue

        if key not in best:
            best[key] = row
            order.append(key)
        elif source_priority(row) < source_priority(best[key]):
            best[key] = row

    result = [best[key] for key in order]

    if return_conflicts:
        return result, conflict_info
    return result


HISTORICAL_PREDICTION_COLUMNS = (
    "competition", "kickoff", "home_team", "away_team",
    "home_score", "away_score", "data_source",
)


_COMPETITION_CACHE: dict[tuple[str, str, str], tuple[str, ...]] = {}
_COMPETITION_LOCK = threading.Lock()
_HISTORY_ROWS_CACHE: dict[tuple[str, str, str, str], tuple[dict[str, Any], ...]] = {}
_HISTORY_ROWS_LOCK = threading.Lock()


def _competitions_for_family(conn, family: str) -> tuple[str, ...]:
    """Libellés source appartenant à une famille, mémorisés par empreinte."""
    from backend.app.v2.team_registry import input_fingerprint

    try:
        path = str(conn.execute("PRAGMA database_list").fetchone()[2])
        fingerprint = input_fingerprint(conn)
        key = (path, fingerprint, family)
        with _COMPETITION_LOCK:
            cached = _COMPETITION_CACHE.get(key)
            if cached is not None:
                return cached
        distinct = conn.execute(
            "SELECT DISTINCT competition FROM historical_matches"
        ).fetchall()
    except Exception:
        return ()
    competitions = []
    for row in distinct:
        value = row[0] if not isinstance(row, dict) else row.get("competition")
        if value and _competition_family(value) == family:
            competitions.append(str(value))
    result = tuple(sorted(set(competitions)))
    with _COMPETITION_LOCK:
        if len(_COMPETITION_CACHE) >= 64:
            _COMPETITION_CACHE.clear()
        _COMPETITION_CACHE[key] = result
    return result


def load_relevant_historical_rows(
    conn,
    competition: Any,
    kickoff: Any,
    *,
    family: str | None = None,
) -> list[dict[str, Any]]:
    """Charge uniquement les résultats historiques utiles à cette prédiction.

    La famille de compétition est résolue en Python (les libellés fournisseurs
    ne sont pas normalisés en SQL), puis la requête ne transporte que les
    colonnes réellement lues par le moteur. Cela évite de charger les colonnes
    brutes volumineuses de tout l'historique à chaque requête.
    """
    family = family or _competition_family(competition)
    competitions = list(_competitions_for_family(conn, family))
    if not competitions:
        return []

    from backend.app.v2.team_registry import input_fingerprint

    try:
        path = str(conn.execute("PRAGMA database_list").fetchone()[2])
        fingerprint = input_fingerprint(conn)
        rows_key = (path, fingerprint, family, str(kickoff))
        with _HISTORY_ROWS_LOCK:
            cached_rows = _HISTORY_ROWS_CACHE.get(rows_key)
            if cached_rows is not None:
                return [dict(row) for row in cached_rows]
    except Exception:
        rows_key = None

    columns = ", ".join(HISTORICAL_PREDICTION_COLUMNS)
    results: list[dict[str, Any]] = []
    # SQLite limite le nombre de paramètres liés ; découper reste rare.
    for start in range(0, len(competitions), 800):
        chunk = competitions[start:start + 800]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT {columns} FROM historical_matches "
            f"WHERE kickoff < ? AND competition IN ({placeholders}) "
            "ORDER BY kickoff DESC",
            (kickoff, *chunk),
        ).fetchall()
        results.extend(dict(row) for row in rows)
    results.sort(key=lambda item: str(item.get("kickoff") or ""), reverse=True)
    if rows_key is not None:
        with _HISTORY_ROWS_LOCK:
            if len(_HISTORY_ROWS_CACHE) >= 32:
                _HISTORY_ROWS_CACHE.clear()
            _HISTORY_ROWS_CACHE[rows_key] = tuple(results)
    return results


def load_all_historical_rows(conn, kickoff: Any) -> list[dict[str, Any]]:
    """Charge l'historique terminé toutes compétitions pour la forme descriptive.

    Le modèle pré-match continue d'utiliser uniquement sa famille de compétition ;
    ce chargement séparé sert au contexte « résultats récents » du rapport.
    """
    from backend.app.v2.team_registry import input_fingerprint

    try:
        path = str(conn.execute("PRAGMA database_list").fetchone()[2])
        rows_key = (path, input_fingerprint(conn), "*", str(kickoff))
        with _HISTORY_ROWS_LOCK:
            cached_rows = _HISTORY_ROWS_CACHE.get(rows_key)
            if cached_rows is not None:
                return [dict(row) for row in cached_rows]
    except Exception:
        rows_key = None

    columns = ", ".join(HISTORICAL_PREDICTION_COLUMNS)
    rows = conn.execute(
        f"SELECT {columns} FROM historical_matches "
        "WHERE kickoff < ? ORDER BY kickoff DESC",
        (kickoff,),
    ).fetchall()
    results = [dict(row) for row in rows]
    if rows_key is not None:
        with _HISTORY_ROWS_LOCK:
            if len(_HISTORY_ROWS_CACHE) >= 32:
                _HISTORY_ROWS_CACHE.clear()
            _HISTORY_ROWS_CACHE[rows_key] = tuple(results)
    return results


def build_pre_match_prediction(
    match: dict[str, Any],
    historical_rows: list[dict[str, Any]],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_date = _date(match.get("kickoff"))
    if target_date is None:
        raise InsufficientHistoryError("La date du match est absente ou invalide.")

    if match.get("home_score") is not None and match.get("away_score") is not None:
        raise InsufficientHistoryError("Ce match a déjà un score enregistré ; l'analyse pré-match est refusée.")

    family = _competition_family(match.get("competition"))
    historical_rows_received = len(historical_rows or [])

    # Ne dédupliquer que les rencontres qui peuvent réellement entrer dans
    # le calcul : même famille de compétition, terminées avant le coup d'envoi
    # et porteuses d'un score. Le diagnostic conserve le nombre de lignes reçues.
    relevant_rows = []
    for row in historical_rows or []:
        if (
            _score(row.get("home_score")) is None
            or _score(row.get("away_score")) is None
            or not _historical_row_precedes_target(
                row.get("kickoff"), match.get("kickoff")
            )
            or _competition_family(row.get("competition")) != family
        ):
            continue
        relevant_rows.append(row)

    historical_rows, conflict_info = _dedupe_historical_rows(
        relevant_rows, return_conflicts=True
    )
    conflict_info["raw_rows"] = historical_rows_received

    from backend.app.historical_quality_audit import (
        canonical_team as shared_canonical_team,
    )
    compatible = []
    for row in historical_rows:
        hs, aws = _score(row.get("home_score")), _score(row.get("away_score"))
        if (
            not _historical_row_precedes_target(
                row.get("kickoff"), match.get("kickoff")
            )
            or hs is None
            or aws is None
        ):
            continue
        if _competition_family(row.get("competition")) == family:
            compatible.append({**row, "home_score": hs, "away_score": aws})

    # Utiliser la même identité canonique pour les noms des équipes.
    compatible = [
        {
            **row,
            "home_team": (
                shared_canonical_team(row.get("home_team"), family)
                or row.get("home_team")
            ),
            "away_team": (
                shared_canonical_team(row.get("away_team"), family)
                or row.get("away_team")
            ),
        }
        for row in compatible
    ]

    if len(compatible) < 20:
        conflict_note = ""
        if conflict_info["conflicting_score_groups"]:
            conflict_note = (
                f" {conflict_info['conflicting_score_groups']} groupe(s) "
                f"de scores contradictoires détecté(s), "
                f"{conflict_info['conflicting_rows_excluded']} ligne(s) exclue(s)."
            )
        raise InsufficientHistoryError(
            f"Historique compatible insuffisant : {len(compatible)} résultat(s) "
            f"avant le coup d'envoi pour la famille de compétition « {family} ». "
            "Importe des saisons terminées de cette compétition avant de prédire."
            + conflict_note
        )

    home_name = str(match.get("home_team") or "")
    away_name = str(match.get("away_team") or "")
    home_key = _text_key(
        shared_canonical_team(home_name, family) or home_name
    )
    away_key = _text_key(
        shared_canonical_team(away_name, family) or away_name
    )
    if not home_key or not away_key or home_key == away_key:
        raise InsufficientHistoryError("Les équipes du match ne sont pas identifiables.")

    home_mean = sum(row["home_score"] for row in compatible) / len(compatible)
    away_mean = sum(row["away_score"] for row in compatible) / len(compatible)

    home_attack = _weighted_context(
        home_key, "home", compatible, target_date, home_mean
    )
    # Correction P0 : une équipe à domicile encaisse en moyenne `away_mean`.
    # Le prior utilisait `home_mean` (1,542 au lieu de 1,237), ce qui gonflait
    # artificiellement la solidité défensive à domicile.
    home_defence = _weighted_context(
        home_key, "home", compatible, target_date, away_mean
    )
    away_attack = _weighted_context(
        away_key, "away", compatible, target_date, away_mean
    )
    away_defence = _weighted_context(
        away_key, "away", compatible, target_date, home_mean
    )

    home_form = _recent_form(home_key, compatible, target_date)
    away_form = _recent_form(away_key, compatible, target_date)
    league_ppg = 3.0 * (sum(1 for r in compatible if r["home_score"] > r["away_score"])
                        + sum(1 for r in compatible if r["home_score"] == r["away_score"]) * (1 / 3)) \
        / len(compatible)
    form_home = _form_effect(home_form.get("points_per_match"), league_ppg)
    form_away = _form_effect(away_form.get("points_per_match"), league_ppg)

    # Expected goals are estimated from scoring and conceding rates, shrunk
    # toward the league baseline. This is a first baseline, not a calibrated model.
    home_lambda = (
        home_attack["goals_for_avg"] * away_defence["goals_against_avg"]
        / max(home_mean, 0.1)
    )
    away_lambda = (
        away_attack["goals_for_avg"] * home_defence["goals_against_avg"]
        / max(away_mean, 0.1)
    )
    # La forme récente influence réellement λ (plafonnée à ±10 %).
    home_lambda *= math.exp(form_home)
    away_lambda *= math.exp(form_away)
    home_lambda = max(0.05, min(4.5, home_lambda))
    away_lambda = max(0.05, min(4.5, away_lambda))

    # Contexte unifié (fusion joueurs/équipes) : s'il est fourni et exploitable,
    # il devient la source des λ. Sinon on garde le modèle collectif historique.
    fusion_context = context if isinstance(context, dict) else None
    if fusion_context and fusion_context.get("mode") not in {"abstain", "insufficient_data"}:
        expected = fusion_context.get("expected_goals") or {}
        if expected.get("home") and expected.get("away"):
            home_lambda = float(expected["home"])
            away_lambda = float(expected["away"])

    probabilities, grid, market_labels = _probability_markets(
        home_lambda, away_lambda, float((fusion_context or {}).get("rho") or 0.0)
    )
    markets = []
    for key, probability in probabilities.items():
        markets.append({
            "market": key,
            "label": market_labels.get(key, key),
            "probability": round(probability, 6),
            "probability_percent": round(probability * 100, 2),
            "fair_odds_no_margin": round(1.0 / probability, 3) if probability > 0 else None,
            "real_odds": None,
            "value_assessment": "non_evaluee_cote_absente",
            "model_status": "baseline_non_calibree",
        })

    scoreline_probabilities = sorted(
        [
            {
                "score": f"{h}-{a}",
                "home_goals": h,
                "away_goals": a,
                "probability": round(p, 6),
                "probability_percent": round(p * 100, 2),
            }
            for h, a, p in grid
        ],
        key=lambda item: item["probability"],
        reverse=True,
    )[:12]

    winning_margins = [
        {"market": key, "label": market_labels[key],
         "probability": round(probabilities[key], 6)}
        for key in (
            "home_win_by_1", "home_win_by_2", "home_win_by_3_plus",
            "away_win_by_1", "away_win_by_2", "away_win_by_3_plus",
        )
    ]

    european_handicaps = []
    for side in ("home", "away"):
        for line in (-2, -1, 1, 2):
            european_handicaps.append({
                "team_side": side,
                "handicap": line,
                "outcomes": _handicap_outcomes(grid, float(line), side, asian=False),
                "note": "Trois issues après application du handicap ; aucune cote réelle jointe.",
            })

    asian_handicaps = []
    for side in ("home", "away"):
        for line in (-1.5, -1.25, -1, -0.75, -0.5, -0.25,
                     0, 0.25, 0.5, 0.75, 1, 1.25, 1.5):
            asian_handicaps.append({
                "team_side": side,
                "handicap": line,
                "outcomes": _handicap_outcomes(grid, float(line), side, asian=True),
                "note": "Probabilités de règlement estimées ; cote réelle absente.",
            })

    def joint_probability(predicate):
        return round(_chance(grid, predicate), 6)

    bet_builder_candidates = [
        {
            "label": "Domicile gagne + plus de 1,5 but",
            "conditions": ["home_win", "over_1_5"],
            "probability": joint_probability(lambda h, a: h > a and h + a >= 2),
        },
        {
            "label": "Domicile ou nul + moins de 4,5 buts",
            "conditions": ["double_chance_1x", "under_4_5"],
            "probability": joint_probability(lambda h, a: h >= a and h + a <= 4),
        },
        {
            "label": "Extérieur ou nul + moins de 3,5 buts",
            "conditions": ["double_chance_x2", "under_3_5"],
            "probability": joint_probability(lambda h, a: h <= a and h + a <= 3),
        },
        {
            "label": "Domicile gagne sans encaisser",
            "conditions": ["home_win", "away_goals_0"],
            "probability": joint_probability(lambda h, a: h > a and a == 0),
        },
        {
            "label": "Extérieur gagne sans encaisser",
            "conditions": ["away_win", "home_goals_0"],
            "probability": joint_probability(lambda h, a: a > h and h == 0),
        },
    ]

    one_x_two = {
        key: probabilities[key] for key in ("home_win", "draw", "away_win")
    }
    most_likely = max(one_x_two, key=one_x_two.get)

    from backend.app.v2.goals_model import grid_truncation

    truncation = grid_truncation(
        home_lambda, away_lambda, float((fusion_context or {}).get("rho") or 0.0)
    )
    probability_checks = {
        "one_x_two_sum": round(sum(one_x_two.values()), 9),
        "btts_sum": round(probabilities["btts_yes"] + probabilities["btts_no"], 9),
        "double_chance_1x_sum": round(
            probabilities["double_chance_1x"] + probabilities["away_win"], 9
        ),
        "over_2_5_plus_under_2_5": round(
            probabilities["over_2_5"] + probabilities["under_2_5"], 9
        ),
        "over_0_5_equals_not_btts_no_scope": round(
            probabilities["over_0_5"], 9
        ),
        "grid": truncation,
        "note": (
            "Les marchés proviennent d'une grille de scores renormalisée ; la queue "
            "hors grille est mesurée et non répartie en silence."
        ),
    }
    labels = {
        "home_win": f"Victoire de {home_name}",
        "draw": "Match nul",
        "away_win": f"Victoire de {away_name}",
    }

    home_context_n = home_attack["matches_used"]
    away_context_n = away_attack["matches_used"]
    support = (
        "modere"
        if home_form["matches_used"] >= 6
        and away_form["matches_used"] >= 6
        and home_context_n >= 3
        and away_context_n >= 3
        else "limite"
    )

    explanation = [
        f"{len(compatible)} résultat(s) terminé(s) de la même famille de compétition ont été retenus, uniquement avant le coup d'envoi.",
        f"Buts attendus estimés : {home_name} {home_lambda:.2f} — {away_name} {away_lambda:.2f}, à partir de moyennes de buts contextualisées et lissées vers la moyenne de la compétition.",
        (
            f"Forme récente ({home_form['matches_used']} match(s)) : "
            f"{home_form['form'] or 'indisponible'} pour {home_name} ; "
            f"forme récente ({away_form['matches_used']} match(s)) : "
            f"{away_form['form'] or 'indisponible'} pour {away_name}. "
            "W = victoire, D = nul, L = défaite, du plus récent au plus ancien."
        ),
    ]

    return {
        "match": {
            "id": match.get("id"),
            "competition": match.get("competition"),
            "kickoff": match.get("kickoff"),
            "home_team": home_name,
            "away_team": away_name,
            "data_source": match.get("data_source"),
        },
        "model": {
            "name": "MatchIQ Poisson historique v2 (Dixon-Coles)",
            "version": "matchiq-2.0.0",
            "status": "baseline_non_calibree",
            "mode": (fusion_context or {}).get("mode", "collective_history"),
            "data_support": support,
            "home_form_effect_log": round(form_home, 4),
            "away_form_effect_log": round(form_away, 4),
            "league_points_per_match": round(league_ppg, 3),
            "dixon_coles_rho": float((fusion_context or {}).get("rho") or 0.0),
            "coverage": (fusion_context or {}).get("coverage"),
            "fusion_notes": (fusion_context or {}).get("notes", []),
            "historical_results_used": len(compatible),
            "historical_rows_received": conflict_info["raw_rows"],
            "conflicting_score_groups_excluded": conflict_info["conflicting_score_groups"],
            "conflicting_historical_rows_excluded": conflict_info["conflicting_rows_excluded"],
            "competition_family": family,
            "home_team_form": home_form,
            "away_team_form": away_form,
            "home_context_matches": home_context_n,
            "away_context_matches": away_context_n,
            "league_average_home_goals": round(home_mean, 3),
            "league_average_away_goals": round(away_mean, 3),
            "expected_goals_home": round(home_lambda, 3),
            "expected_goals_away": round(away_lambda, 3),
            "training_cutoff": target_date.isoformat(),
        },
        "market_probabilities": {
            key: round(value, 6) for key, value in probabilities.items()
        },
        "probability_checks": probability_checks,
        "markets": markets,
        "scoreline_probabilities": scoreline_probabilities,
        "winning_margins": winning_margins,
        "european_handicaps": european_handicaps,
        "asian_handicaps": asian_handicaps,
        "bet_builder_candidates": bet_builder_candidates,
        "market_catalog": _market_catalog(),
        "market_labels": market_labels,
        "most_likely_1x2": {
            "market": most_likely,
            "label": labels[most_likely],
            "probability": round(one_x_two[most_likely], 6),
        },
        "betting_assessment": {
            "status": "odds_missing",
            "action": "NO_VALUE_BET_RECOMMENDATION",
            "real_odds_available": False,
            "message": (
                "Les probabilités sont calculées, mais aucune cote bookmaker réelle "
                "n'est connectée. MatchIQ ne peut donc pas confirmer de value bet. "
                "Le résultat le plus probable n'est pas nécessairement un pari rentable."
            ),
        },
        "explanation": explanation,
        "limitations": [
            "Modèle de base à partir des scores ; il n'utilise pas encore les tirs, xG réels, compositions ou blessures.",
            "Probabilités non calibrées ; le backtest historique disponible reste exploratoire et ne garantit pas la généralisation hors échantillon.",
            "Les cotes bookmaker réelles ne sont pas connectées.",
            "Les saisons antérieures au coup d'envoi sont seules utilisées afin d'éviter la fuite de données futures.",
        ],
    }
