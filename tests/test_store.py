import sqlite3

import pytest

from blendbot import store
from blendbot.config import EngineConfig
from blendbot.engine import DIMS, Bottle, Goal, rank_blends

CFG = EngineConfig()
GOAL = Goal(target={"heat": 1.0, "body": 2.0, "sweet_vanilla": 2.0})


def profile(**dims):
    p = {d: 2.0 for d in DIMS}
    p.update(dims)
    return p


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    yield c
    c.close()


def seed(conn):
    store.add_bottle(conn, "Hot", profile(heat=4.0, body=3.0, sweet_vanilla=3.0), "tasted")
    store.add_bottle(conn, "Thin", profile(heat=0.0, body=1.0, sweet_vanilla=1.0), "tasted")
    return [store.latest_bottle(conn, "Hot"), store.latest_bottle(conn, "Thin")]


# --- bottles ------------------------------------------------------------------


def test_bottle_round_trips_with_unknown_dimension(conn):
    store.add_bottle(conn, "X", profile(smoke=None), "tasted")
    b = store.latest_bottle(conn, "X")
    assert b.profile["smoke"] is None
    assert b.profile["heat"] == 2.0


def test_source_maps_to_engine_tier(conn):
    store.add_bottle(conn, "T", profile(), "tasted")
    store.add_bottle(conn, "W", profile(), "wishart")
    store.add_bottle(conn, "G", profile(), "llm_guess")
    assert store.latest_bottle(conn, "T").tier == "measured"
    assert store.latest_bottle(conn, "W").tier == "wishart"
    assert store.latest_bottle(conn, "G").tier == "llm_guess"


def test_unknown_source_is_rejected(conn):
    with pytest.raises(ValueError):
        store.add_bottle(conn, "X", profile(), "rumour")


def test_editing_a_bottle_adds_a_version_and_keeps_history(conn):
    store.add_bottle(conn, "X", profile(heat=3.0), "llm_guess")
    store.add_bottle(conn, "X", profile(heat=1.0), "tasted")
    assert store.latest_bottle(conn, "X").profile["heat"] == 1.0
    versions = store.bottle_versions(conn, "X")
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[0]["profile"]["heat"] == 3.0
    assert versions[0]["source"] == "llm_guess"


def test_latest_bottle_missing_returns_none(conn):
    assert store.latest_bottle(conn, "nope") is None


def test_bottles_table_is_append_only(conn):
    store.add_bottle(conn, "X", profile(), "tasted")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE bottles SET name = 'Y'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM bottles")


# --- blend records ------------------------------------------------------------


def test_blend_record_stores_config_and_proposals(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, result)
    rec = store.get_blend_record(conn, rid)
    assert rec["config_hash"] == CFG.hash()
    assert [p["shares"] for p in rec["proposals"]] == [list(p.shares) for p in result.proposals]
    assert {b["name"] for b in rec["bottles"]} == {"Hot", "Thin"}


def test_same_config_is_stored_once(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    store.create_blend_record(conn, bottles, GOAL, CFG, result)
    store.create_blend_record(conn, bottles, GOAL, CFG, result)
    assert conn.execute("SELECT COUNT(*) FROM configs").fetchone()[0] == 1


def test_replay_reproduces_the_stored_proposals_exactly(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    assert result.proposals, "fixture should yield proposals"
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, result)
    assert store.replay(conn, rid) == result


def test_replay_ignores_later_edits_to_the_bottle_table(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, result)
    store.add_bottle(conn, "Hot", profile(heat=0.0, body=0.0), "tasted")
    assert store.replay(conn, rid) == result


def test_replay_ignores_later_config_changes(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, result)
    other = EngineConfig(margin=5.0)
    result2 = rank_blends(bottles, GOAL, other)
    store.create_blend_record(conn, bottles, GOAL, other, result2)
    assert store.replay(conn, rid) == result


def test_blend_records_and_configs_are_append_only(conn):
    bottles = seed(conn)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, rank_blends(bottles, GOAL, CFG))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE blend_records SET config_hash = 'x' WHERE id = ?", (rid,))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM configs")


# --- ratings ------------------------------------------------------------------


def test_rating_requires_a_valid_blend_record(conn):
    with pytest.raises(sqlite3.IntegrityError):
        store.add_rating(conn, 999, stars=4)


def test_rating_is_stored_against_its_record(conn):
    bottles = seed(conn)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, rank_blends(bottles, GOAL, CFG))
    store.add_rating(
        conn,
        rid,
        stars=2,
        tags=("too_hot",),
        dimension="heat",
        direction="too_much",
        palate_state="tired",
        explanation_mode="template",
        prose_match=False,
    )
    row = conn.execute("SELECT * FROM ratings WHERE record_id = ?", (rid,)).fetchone()
    assert row["stars"] == 2
    assert row["direction"] == "too_much"
    assert row["excluded_from_eval"] == 0


# --- listing -------------------------------------------------------------------


def test_latest_bottles_returns_one_current_version_per_name(conn):
    store.add_bottle(conn, "A", profile(heat=3.0), "llm_guess")
    store.add_bottle(conn, "A", profile(heat=1.0), "tasted")
    store.add_bottle(conn, "B", profile(), "tasted")
    bottles = {b.name: b for b in store.latest_bottles(conn)}
    assert set(bottles) == {"A", "B"}
    assert bottles["A"].profile["heat"] == 1.0
    assert bottles["A"].tier == "measured"


def test_latest_bottles_is_empty_on_a_fresh_database(conn):
    assert store.latest_bottles(conn) == []


def test_blend_record_remembers_the_goal_name(conn):
    bottles = seed(conn)
    result = rank_blends(bottles, GOAL, CFG)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, result, goal_name="smoother")
    assert store.get_blend_record(conn, rid)["goal"]["name"] == "smoother"
    assert store.replay(conn, rid) == result  # replay still works with the extra key


def test_goal_name_is_optional(conn):
    bottles = seed(conn)
    rid = store.create_blend_record(conn, bottles, GOAL, CFG, rank_blends(bottles, GOAL, CFG))
    assert store.get_blend_record(conn, rid)["goal"].get("name") is None
