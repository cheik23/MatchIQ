from backend.app.api_football_odds_provider import extract_match_winner_odds


def test_extract_best_match_winner_odds_across_bookmakers():
    payload = {"response":[{"teams":{"home":{"name":"Arsenal"},"away":{"name":"Chelsea"}},"bookmakers":[
        {"name":"Book A","bets":[{"name":"Match Winner","values":[{"value":"Home","odd":"1.70"},{"value":"Draw","odd":"3.8"},{"value":"Away","odd":"5.1"}]}]},
        {"name":"Book B","bets":[{"name":"Match Winner","values":[{"value":"Home","odd":"1.75"},{"value":"Draw","odd":"3.7"},{"value":"Away","odd":"5.0"}]}]},
    ]}]}
    result = extract_match_winner_odds(payload, "Arsenal", "Chelsea")
    assert result["home"]["odd"] == 1.75
    assert result["home"]["bookmaker"] == "Book B"
    assert result["draw"]["odd"] == 3.8


def test_extract_no_odds_is_empty():
    assert extract_match_winner_odds({"response": []}, "A", "B") == {}
