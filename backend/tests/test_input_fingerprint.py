import sqlite3

from backend.app.v2.team_registry import input_fingerprint

TABLES = (
    ("historical_matches", "updated_at"),
    ("fixtures", "updated_at"),
    ("player_match_stats", "captured_at"),
    ("players", "updated_at"),
    ("player_team_memberships", "observed_at"),
    ("availability_events", "observed_at"),
    ("lineups", "observed_at"),
    ("teams", "updated_at"),
    ("team_aliases", "created_at"),
)


def test_input_fingerprint_changes_after_external_commit(tmp_path):
    path = tmp_path / "fingerprint.sqlite3"
    writer = sqlite3.connect(path)
    for table, column in TABLES:
        writer.execute(f"CREATE TABLE {table} ({column} TEXT)")
    writer.execute("INSERT INTO teams VALUES ('2026-01-01')")
    writer.commit()

    before = input_fingerprint(writer)

    external = sqlite3.connect(path)
    external.execute("INSERT INTO teams VALUES ('2026-02-01')")
    external.commit()

    # Une nouvelle connexion est le cas réel de la route : son data_version
    # repart à 1, donc le cache par version seul ne pouvait pas voir l'écriture.
    fresh = sqlite3.connect(path)
    after = input_fingerprint(fresh)

    assert after != before
    assert after.startswith("0:|0:|0:|0:|0:|0:|0:|2:")
