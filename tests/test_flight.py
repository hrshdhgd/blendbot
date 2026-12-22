import random
import re

import pytest

from blendbot import flight, store
from blendbot.config import EngineConfig
from blendbot.engine import DIMS, Goal, rank_blends

CFG = EngineConfig()


def profile(**dims):
    p = {d: 2.0 for d in DIMS}
    p.update(dims)
    return p


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    yield c
    c.close()


def make_record(conn, goal, *, expect_top=None):
    store.add_bottle(conn, "Hot", profile(heat=4.0, body=3.0, sweet_vanilla=3.0), "tasted")
    store.add_bottle(conn, "Thin", profile(heat=0.0, body=1.0, sweet_vanilla=1.0), "tasted")
    bottles = [store.latest_bottle(conn, "Hot"), store.latest_bottle(conn, "Thin")]
    result = rank_blends(bottles, goal, CFG)
    assert result.proposals, "fixture should produce a proposal"
    if expect_top is not None:
        assert result.proposals[0].shares == expect_top
    return store.create_blend_record(conn, bottles, goal, CFG, result)


# Optimum is exactly 50/50 -> the engine blend is the equal split.
NEAR_EQUAL_GOAL = Goal(target={"heat": 2.0, "body": 2.0, "sweet_vanilla": 2.0})
# Optimum sits at 40/60 -> far enough from equal to keep the equal split as the S arm.
SKEWED_GOAL = Goal(target={"heat": 1.6, "body": 1.8, "sweet_vanilla": 1.8})


def glasses(conn, flight_id):
    return conn.execute(
        "SELECT * FROM glasses WHERE flight_id = ? ORDER BY position", (flight_id,)
    ).fetchall()


import json  # noqa: E402


def shares_of(row):
    return json.loads(row["ratios_json"])


# --- building -----------------------------------------------------------------


def test_standard_flight_has_three_arms_with_unique_codes_and_positions(conn):
    rid = make_record(conn, SKEWED_GOAL, expect_top=(40, 60))
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    rows = glasses(conn, fid)
    assert sorted(r["arm"] for r in rows) == ["B", "E", "S"]
    assert len({r["code"] for r in rows}) == 3
    assert all(re.fullmatch(r"[A-Z]{3}", r["code"]) for r in rows)
    assert [r["position"] for r in rows] == [1, 2, 3]


def test_engine_glass_uses_the_proposed_shares(conn):
    rid = make_record(conn, SKEWED_GOAL, expect_top=(40, 60))
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    e = next(r for r in glasses(conn, fid) if r["arm"] == "E")
    assert shares_of(e) == {"Hot": 40, "Thin": 60}


def test_best_single_glass_is_the_best_bottle_poured_straight(conn):
    rid = make_record(conn, SKEWED_GOAL)
    best = store.get_blend_record(conn, rid)["best_single_name"]
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    b = next(r for r in glasses(conn, fid) if r["arm"] == "B")
    assert shares_of(b) == {best: 100}


def test_split_arm_is_equal_when_engine_blend_is_far_from_equal(conn):
    rid = make_record(conn, SKEWED_GOAL, expect_top=(40, 60))
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    s = next(r for r in glasses(conn, fid) if r["arm"] == "S")
    assert shares_of(s) == {"Hot": 50, "Thin": 50}


def test_split_arm_is_skewed_when_engine_blend_is_near_equal(conn):
    rid = make_record(conn, NEAR_EQUAL_GOAL, expect_top=(50, 50))
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    rows = glasses(conn, fid)
    e = next(r for r in rows if r["arm"] == "E")
    s = next(r for r in rows if r["arm"] == "S")
    assert shares_of(s) != shares_of(e)
    assert shares_of(s) == {"Hot": 70, "Thin": 30}


def test_duplicate_flight_replaces_split_with_a_second_pour_of_the_best_bottle(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, duplicate=True, rng=random.Random(1))
    rows = glasses(conn, fid)
    assert sorted(r["arm"] for r in rows) == ["B", "D", "E"]
    b = next(r for r in rows if r["arm"] == "B")
    d = next(r for r in rows if r["arm"] == "D")
    assert shares_of(d) == shares_of(b)
    assert d["code"] != b["code"]
    kind = conn.execute("SELECT kind FROM flights WHERE id = ?", (fid,)).fetchone()["kind"]
    assert kind == "duplicate"


def test_same_seed_gives_same_codes_and_order(conn):
    rid = make_record(conn, SKEWED_GOAL)
    f1 = flight.build_flight(conn, rid, rng=random.Random(5))
    f2 = flight.build_flight(conn, rid, rng=random.Random(5))
    a = [(r["arm"], r["code"], r["position"]) for r in glasses(conn, f1)]
    b = [(r["arm"], r["code"], r["position"]) for r in glasses(conn, f2)]
    assert a == b


def test_cannot_build_a_flight_when_there_is_no_proposal(conn):
    store.add_bottle(conn, "A", profile(), "tasted")
    store.add_bottle(conn, "B", profile(), "tasted")
    bottles = [store.latest_bottle(conn, "A"), store.latest_bottle(conn, "B")]
    goal = Goal(target={"heat": 1.0})
    rid = store.create_blend_record(conn, bottles, goal, CFG, rank_blends(bottles, goal, CFG))
    with pytest.raises(ValueError):
        flight.build_flight(conn, rid)


# --- blinding -----------------------------------------------------------------


def test_pour_instructions_do_not_reveal_which_glass_is_which(conn):
    rid = make_record(conn, SKEWED_GOAL, expect_top=(40, 60))
    fid = flight.build_flight(conn, rid, rng=random.Random(1), pour_ml=25)
    instructions = flight.pour_instructions(conn, fid)
    assert len(instructions) == 3
    for item in instructions:
        assert set(item) == {"code", "position", "ml"}
        assert sum(item["ml"].values()) == pytest.approx(25)
    flat = json.dumps(instructions)
    assert '"arm"' not in flat


def test_pour_amounts_follow_the_shares(conn):
    rid = make_record(conn, SKEWED_GOAL, expect_top=(40, 60))
    fid = flight.build_flight(conn, rid, rng=random.Random(1), pour_ml=25)
    e_code = next(r["code"] for r in glasses(conn, fid) if r["arm"] == "E")
    item = next(i for i in flight.pour_instructions(conn, fid) if i["code"] == e_code)
    assert item["ml"] == {"Hot": pytest.approx(10.0), "Thin": pytest.approx(15.0)}


def test_reveal_is_refused_until_the_flight_is_ranked(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    with pytest.raises(flight.FlightNotRanked):
        flight.reveal(conn, fid)


# --- ranking and reveal -------------------------------------------------------


def codes_of(conn, fid):
    return [r["code"] for r in glasses(conn, fid)]


def test_ranking_must_be_a_forced_permutation(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    c1, c2, c3 = codes_of(conn, fid)
    with pytest.raises(ValueError):
        flight.record_ranking(conn, fid, {c1: 1, c2: 1, c3: 2})  # tie
    with pytest.raises(ValueError):
        flight.record_ranking(conn, fid, {c1: 1, c2: 2})  # missing glass
    with pytest.raises(ValueError):
        flight.record_ranking(conn, fid, {c1: 1, c2: 2, "ZZZ": 3})  # unknown code


def test_ranking_cannot_be_overwritten(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    c1, c2, c3 = codes_of(conn, fid)
    flight.record_ranking(conn, fid, {c1: 1, c2: 2, c3: 3})
    with pytest.raises(ValueError):
        flight.record_ranking(conn, fid, {c1: 3, c2: 2, c3: 1})


def test_reveal_after_ranking_returns_arms_in_rank_order(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    rows = {r["arm"]: r["code"] for r in glasses(conn, fid)}
    flight.record_ranking(conn, fid, {rows["E"]: 1, rows["S"]: 2, rows["B"]: 3})
    revealed = flight.reveal(conn, fid)
    assert [r["arm"] for r in revealed] == ["E", "S", "B"]
    assert [r["rank"] for r in revealed] == [1, 2, 3]
    assert revealed[0]["code"] == rows["E"]


def test_stars_and_tags_are_optional_and_stored(conn):
    rid = make_record(conn, SKEWED_GOAL)
    fid = flight.build_flight(conn, rid, rng=random.Random(1))
    c1, c2, c3 = codes_of(conn, fid)
    flight.record_ranking(
        conn, fid, {c1: 2, c2: 1, c3: 3}, stars={c2: 4}, tags={c1: ["too_hot"]}
    )
    row = conn.execute(
        "SELECT stars, tags_json FROM glasses WHERE flight_id = ? AND code = ?", (fid, c2)
    ).fetchone()
    assert row["stars"] == 4
    row = conn.execute(
        "SELECT tags_json FROM glasses WHERE flight_id = ? AND code = ?", (fid, c1)
    ).fetchone()
    assert json.loads(row["tags_json"]) == ["too_hot"]
