from backend.app.match_identity import (
    dedupe_upcoming_matches,
    historical_source_priority,
    merge_match_observations,
    normalize_team,
    same_fixture,
)
from backend.app.recommendation_service import (
    same_fixture as service_same_fixture,
)


def fixture(**overrides):
    row = {
        "id": "api:100",
        "competition": "France · Ligue 1",
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "kickoff": "2026-10-31T19:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "api_football",
    }
    row.update(overrides)
    return row


def test_team_aliases_use_competition_specific_canonicalization():
    assert normalize_team("Paris Saint-Germain FC", "France · Ligue 1") == \
        normalize_team("PSG", "France · Ligue 1")
    assert normalize_team("Olympique de Marseille", "France · Ligue 1") == \
        normalize_team("OM", "France · Ligue 1")


def test_same_fixture_matches_different_provider_ids_and_aliases():
    first = fixture()
    second = fixture(
        id="espn:900",
        home_team="Paris Saint-Germain FC",
        away_team="Olympique de Marseille",
        data_source="espn",
    )
    assert same_fixture(first, second)
    assert service_same_fixture(first, second)


def test_different_competitions_are_not_merged():
    first = fixture()
    second = fixture(competition="Spain · La Liga")
    assert not same_fixture(first, second)


def test_date_only_observation_matches_same_local_calendar_day():
    dated = fixture(kickoff="2026-10-31")
    timed = fixture(kickoff="2026-10-31T20:00:00+00:00")
    assert same_fixture(dated, timed)


def test_date_only_observation_does_not_match_next_day():
    dated = fixture(kickoff="2026-10-31")
    next_day = fixture(kickoff="2026-11-01T12:00:00+00:00")
    assert not same_fixture(dated, next_day)


def test_merge_fills_missing_fields_and_keeps_provenance():
    api = fixture(venue=None)
    espn = fixture(
        id="espn:900",
        home_team="Paris Saint-Germain FC",
        away_team="Olympique de Marseille",
        venue="Parc des Princes",
        data_source="espn",
    )

    merged = merge_match_observations([espn, api])

    assert merged["id"] == "api:100"
    assert merged["data_source"] == "api_football"
    assert merged["venue"] == "Parc des Princes"
    assert merged["field_sources"]["venue"] == "espn"
    assert set(merged["source_ids"]) == {"api_football", "espn"}
    assert len(merged["data_sources"]) == 2
    assert merged["source_conflicts"] == []


def test_merge_flags_conflicting_scores_without_hiding_them():
    api = fixture(home_score=2, away_score=1)
    espn = fixture(
        id="espn:900",
        data_source="espn",
        home_score=1,
        away_score=0,
    )

    merged = merge_match_observations([espn, api])
    conflicts = {item["field"]: item["observations"] for item in merged["source_conflicts"]}

    assert merged["home_score"] == 2
    assert merged["away_score"] == 1
    assert len(conflicts["home_score"]) == 2
    assert len(conflicts["away_score"]) == 2


def test_upcoming_dedupe_merges_instead_of_dropping_complementary_data():
    api = fixture(venue=None)
    espn = fixture(
        id="espn:900",
        data_source="espn",
        venue="Parc des Princes",
    )

    rows, duplicates = dedupe_upcoming_matches([espn, api])

    assert duplicates == 1
    assert len(rows) == 1
    assert rows[0]["venue"] == "Parc des Princes"
    assert set(rows[0]["source_ids"]) == {"api_football", "espn"}


def test_history_priority_preserves_existing_historical_policy():
    assert historical_source_priority("openfootball") > \
        historical_source_priority("api_football")
    assert historical_source_priority("football-data.org") > \
        historical_source_priority("espn")

def test_openfootball_europe_is_a_distinct_source():
    from backend.app.match_identity import normalize_source

    assert normalize_source("openfootball-europe") == "openfootball_europe"
    assert normalize_source("openfootball-europe-history") == "openfootball_europe"
    assert normalize_source("openfootball") == "openfootball"


def test_api_football_fixture_identifier_is_extracted():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "api-football:1590082",
        "data_source": "api_football",
    })

    assert result["external_id"] == "1590082"
    assert result["identifier_kind"] == "provider_id"


def test_api_football_history_identifier_is_unwrapped():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "history:api-football:1590082",
        "data_source": "api_football",
    })

    assert result["external_id"] == "1590082"


def test_espn_identifier_keeps_competition_scope():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "espn-arg.1-401841629",
        "data_source": "espn",
    })

    assert result["external_id"] == "arg.1:401841629"
    assert result["source_scope"] == "arg.1"
    assert result["identifier_kind"] == "provider_id"


def test_football_data_org_prefers_explicit_external_id():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "football-data-org:555060",
        "external_id": "555060",
        "competition_code": "BSA",
        "data_source": "football-data.org",
    })

    assert result["external_id"] == "555060"
    assert result["source_scope"] == "BSA"
    assert result["identifier_kind"] == "provider_id"


def test_openligadb_fixture_and_history_ids_resolve_to_match_id():
    from backend.app.match_identity import extract_source_identifier

    fixture_result = extract_source_identifier({
        "id": "openligadb-83223",
        "data_source": "openligadb",
    })
    history_result = extract_source_identifier({
        "id": "history:bl1:2023:openligadb-66630",
        "data_source": "openligadb",
    })

    assert fixture_result["external_id"] == "83223"
    assert history_result["external_id"] == "66630"


def test_openfootball_hash_is_marked_as_stable_adapter_key():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "openfootball:00713b5878fdcc1bd77b",
        "data_source": "openfootball",
    })

    assert result["external_id"] == "00713b5878fdcc1bd77b"
    assert result["identifier_kind"] == "provider_stable_key"


def test_openfootball_europe_hash_keeps_separate_namespace():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "openfootball-europe-history:0002ec2e41d0e618a5ce685c",
        "data_source": "openfootball-europe",
    })

    assert result["source"] == "openfootball_europe"
    assert result["identifier_kind"] == "provider_stable_key"


def test_football_data_uk_history_keeps_composite_key():
    from backend.app.match_identity import extract_source_identifier

    result = extract_source_identifier({
        "id": "history:football-data-fr1:2223:149",
        "data_source": "football-data.co.uk",
    })

    assert result["external_id"] == "football-data-fr1:2223:149"
    assert result["identifier_kind"] == "provider_stable_key"


def test_unknown_source_does_not_receive_a_guessed_identifier():
    from backend.app.match_identity import extract_source_identifier

    assert extract_source_identifier({
        "id": "some-internal-id",
        "data_source": "unknown-provider",
    }) is None


def test_history_merge_ignores_football_data_uk_noon_as_unconfirmed_hour():
    from backend.app.match_identity import HISTORY_SOURCE_PRIORITY

    precise = fixture(
        id="openfootball-history:abc",
        data_source="openfootball",
        kickoff="2023-08-13T18:45:00+00:00",
    )
    placeholder = fixture(
        id="history:football-data-fr1:2324:5",
        data_source="football-data.co.uk",
        kickoff="2023-08-13T12:00:00+00:00",
    )

    merged = merge_match_observations(
        [placeholder, precise],
        priorities=HISTORY_SOURCE_PRIORITY,
        entity_type="history",
    )

    assert merged["kickoff"] == "2023-08-13T18:45:00+00:00"
    assert merged["field_sources"]["kickoff"] == "openfootball"
    assert not any(
        conflict["field"] == "kickoff"
        for conflict in merged["source_conflicts"]
    )


def test_fixture_merge_keeps_noon_disagreement_open():
    precise = fixture(
        id="openfootball-fixture:abc",
        data_source="openfootball",
        kickoff="2026-10-31T18:45:00+00:00",
    )
    noon = fixture(
        id="football-data-fr1:abc",
        data_source="football-data.co.uk",
        kickoff="2026-10-31T12:00:00+00:00",
    )

    merged = merge_match_observations(
        [precise, noon],
        entity_type="fixture",
    )

    assert any(
        conflict["field"] == "kickoff"
        for conflict in merged["source_conflicts"]
    )


def test_history_merge_keeps_non_noon_football_data_uk_time_conflict():
    from backend.app.match_identity import HISTORY_SOURCE_PRIORITY

    precise = fixture(
        id="openfootball-history:def",
        data_source="openfootball",
        kickoff="2023-08-13T18:45:00+00:00",
    )
    other_time = fixture(
        id="history:football-data-fr1:2324:6",
        data_source="football-data.co.uk",
        kickoff="2023-08-13T13:00:00+00:00",
    )

    merged = merge_match_observations(
        [precise, other_time],
        priorities=HISTORY_SOURCE_PRIORITY,
        entity_type="history",
    )

    assert any(
        conflict["field"] == "kickoff"
        for conflict in merged["source_conflicts"]
    )



def test_multisource_aliases_cover_audited_duplicate_pairs():
    from backend.app.match_identity import match_identity, same_fixture

    pairs = [
        # Portugal
        (
            "Europe · Liga Portugal", "C.D. Nacional", "Académico de Viseu",
            "Portugal · Primeira Liga", "CD Nacional", "Académico de Viseu FC",
        ),
        (
            "Europe · Liga Portugal", "Maritimo", "Santa Clara",
            "Portugal · Primeira Liga", "CS Marítimo", "CD Santa Clara",
        ),
        (
            "Europe · Liga Portugal", "Arouca", "C.D. Nacional",
            "Portugal · Primeira Liga", "FC Arouca", "CD Nacional",
        ),

        # Allemagne
        (
            "Europe · Bundesliga", "Hamburg SV", "Borussia Mönchengladbach",
            "Germany · Bundesliga", "Hamburger SV", "Borussia Mönchengladbach",
        ),
        (
            "Europe · Bundesliga", "Eintracht Frankfurt", "Hamburg SV",
            "Germany · Bundesliga", "Eintracht Frankfurt", "Hamburger SV",
        ),
        (
            "Europe · Bundesliga", "VfB Stuttgart", "Werder Bremen",
            "Germany · Bundesliga", "VfB Stuttgart", "SV Werder Bremen",
        ),
        (
            "Europe · Bundesliga", "Borussia Dortmund", "SV Elversberg",
            "Germany · Bundesliga", "Borussia Dortmund", "SV 07 Elversberg",
        ),

        # Pays-Bas
        (
            "Europe · Eredivisie", "Excelsior", "Go Ahead Eagles",
            "Pays-Bas · Eredivisie", "SBV Excelsior", "Go Ahead Eagles",
        ),
        (
            "Europe · Eredivisie", "Excelsior", "FC Twente",
            "Pays-Bas · Eredivisie", "SBV Excelsior", "FC Twente '65",
        ),
        (
            "Europe · Eredivisie", "Fortuna Sittard", "Telstar",
            "Pays-Bas · Eredivisie", "Fortuna Sittard", "Telstar 1963",
        ),
        (
            "Europe · Eredivisie", "Telstar", "FC Utrecht",
            "Pays-Bas · Eredivisie", "Telstar 1963", "FC Utrecht",
        ),
        (
            "Europe · Eredivisie", "Willem II", "PEC Zwolle",
            "Pays-Bas · Eredivisie", "Willem II Tilburg", "PEC Zwolle",
        ),

        # Italie
        (
            "Europe · Serie A", "Torino", "Lecce",
            "Italie · Serie A", "Torino FC", "US Lecce",
        ),
        (
            "Europe · Serie A", "Juventus", "Napoli",
            "Italie · Serie A", "Juventus FC", "SSC Napoli",
        ),
        (
            "Europe · Serie A", "Frosinone", "Torino",
            "Italie · Serie A", "Frosinone Calcio", "Torino FC",
        ),
        (
            "Europe · Serie A", "Lecce", "Genoa",
            "Italie · Serie A", "US Lecce", "Genoa CFC",
        ),
        (
            "Europe · Serie A", "Cagliari", "Frosinone",
            "Italie · Serie A", "Cagliari Calcio", "Frosinone Calcio",
        ),
        (
            "Europe · Serie A", "Lazio", "Cagliari",
            "Italie · Serie A", "SS Lazio", "Cagliari Calcio",
        ),
        (
            "Europe · Serie A", "Venezia", "Udinese",
            "Italie · Serie A", "Venezia FC", "Udinese Calcio",
        ),

        # France
        (
            "Europe · Ligue 1", "Paris Saint-Germain", "Troyes",
            "France · Ligue 1", "Paris Saint-Germain FC", "ES Troyes AC",
        ),
    ]

    kickoff = "2026-11-07T15:00:00+00:00"

    for index, pair in enumerate(pairs, 1):
        comp_a, home_a, away_a, comp_b, home_b, away_b = pair

        left = {
            "competition": comp_a,
            "home_team": home_a,
            "away_team": away_a,
            "kickoff": kickoff,
        }
        right = {
            "competition": comp_b,
            "home_team": home_b,
            "away_team": away_b,
            "kickoff": kickoff,
        }

        assert match_identity(left) == match_identity(right), (
            f"Paire {index} : identités différentes : "
            f"{match_identity(left)} / {match_identity(right)}"
        )
        assert same_fixture(left, right), f"Paire {index} non rapprochée."


def test_competition_aliases_do_not_merge_different_opponents():
    from backend.app.match_identity import same_fixture

    first = {
        "competition": "Europe · Eredivisie",
        "home_team": "Excelsior",
        "away_team": "FC Twente",
        "kickoff": "2026-11-07T20:00:00+00:00",
    }
    other_opponent = {
        "competition": "Pays-Bas · Eredivisie",
        "home_team": "SBV Excelsior",
        "away_team": "Go Ahead Eagles",
        "kickoff": "2026-11-07T20:00:00+00:00",
    }

    assert not same_fixture(first, other_opponent)


def test_competition_aliases_do_not_merge_different_dates():
    from backend.app.match_identity import same_fixture

    first = {
        "competition": "Europe · Bundesliga",
        "home_team": "Hamburg SV",
        "away_team": "Borussia Mönchengladbach",
        "kickoff": "2026-11-07T15:00:00+00:00",
    }
    next_day = {
        "competition": "Germany · Bundesliga",
        "home_team": "Hamburger SV",
        "away_team": "Borussia Mönchengladbach",
        "kickoff": "2026-11-08T15:00:00+00:00",
    }

    assert not same_fixture(first, next_day)


def test_competition_aliases_preserve_home_away_order():
    from backend.app.match_identity import same_fixture

    first = {
        "competition": "Italie · Serie A",
        "home_team": "Juventus",
        "away_team": "Napoli",
        "kickoff": "2026-11-07T15:00:00+00:00",
    }
    reversed_fixture = {
        "competition": "Europe · Serie A",
        "home_team": "SSC Napoli",
        "away_team": "Juventus FC",
        "kickoff": "2026-11-07T15:00:00+00:00",
    }

    assert not same_fixture(first, reversed_fixture)


def test_competition_aliases_are_not_applied_to_other_leagues():
    from backend.app.match_identity import normalize_team

    bundesliga = normalize_team("SV 07 Elversberg", "germany bundesliga")
    second_division = normalize_team("SV 07 Elversberg", "germany 2 bundesliga")

    assert bundesliga == "elversberg"
    assert second_division == "sv 07 elversberg"
