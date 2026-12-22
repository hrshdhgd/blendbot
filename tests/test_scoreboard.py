import random

import pytest

from blendbot import flight, scoreboard, store
from blendbot.config import EngineConfig
from blendbot.engine import DIMS, Goal, rank_blends

CFG = EngineConfig()
GOAL = Goal(target={"heat": 1.6, "body": 1.8, "sweet_vanilla": 1.8})


def profile(**dims):
    p = {d: 2.0 for d in DIMS}
    p.update(dims)
    return p


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    store.add_bottle(c, "Hot", profile(heat=4.0, body=3.0, sweet_vanilla=3.0), "tasted")
    store.add_bottle(c, "Thin", profile(heat=0.0, body=1.0, sweet_vanilla=1.0), "tasted")
    yield c
    c.close()


@pytest.fixture
def record_id(conn):
    bottles = [store.latest_bottle(conn, "Hot"), store.latest_bottle(conn, "Thin")]
    result = rank_blends(bottles, GOAL, CFG)
    return store.create_blend_record(conn, bottles, GOAL, CFG, result)


def add_flight(conn, record_id, order, *, duplicate=False, excluded=False, rank=True):
    """order: arms from first to last place, e.g. 'EBS' (E ranked first)."""
    fid = flight.build_flight(conn, record_id, duplicate=duplicate, rng=random.Random(len(order)))
    if rank:
        code_of = {
            r["arm"]: r["code"]
            for r in conn.execute("SELECT arm, code FROM glasses WHERE flight_id = ?", (fid,))
        }
        flight.record_ranking(conn, fid, {code_of[arm]: i + 1 for i, arm in enumerate(order)})
    if excluded:
        conn.execute("UPDATE glasses SET excluded_from_eval = 1 WHERE flight_id = ?", (fid,))
        conn.commit()
    return fid


def passing_twelve(conn, record_id):
    # E first in 7, E above S in 8 (the extra one: B first, E second, S third).
    for _ in range(7):
        add_flight(conn, record_id, "EBS")
    add_flight(conn, record_id, "BES")
    for _ in range(4):
        add_flight(conn, record_id, "BSE")


# --- Gate 1 -------------------------------------------------------------------


def test_no_flights_is_pending(conn):
    g = scoreboard.gate1(conn)
    assert (g.n, g.status) == (0, "pending")


def test_eleven_complete_flights_is_still_pending(conn, record_id):
    for _ in range(11):
        add_flight(conn, record_id, "EBS")
    g = scoreboard.gate1(conn)
    assert g.n == 11 and g.status == "pending"


def test_gate_passes_at_exactly_the_thresholds(conn, record_id):
    passing_twelve(conn, record_id)
    g = scoreboard.gate1(conn)
    assert (g.n, g.e_first, g.e_beats_s, g.status) == (12, 7, 8, "pass")


def test_gate_fails_if_e_wins_first_place_one_time_too_few(conn, record_id):
    for _ in range(6):
        add_flight(conn, record_id, "EBS")
    for _ in range(2):
        add_flight(conn, record_id, "BES")  # E beats S but is not first
    for _ in range(4):
        add_flight(conn, record_id, "BSE")
    g = scoreboard.gate1(conn)
    assert (g.e_first, g.e_beats_s, g.status) == (6, 8, "fail")


def test_fail_with_e_beating_s_but_not_b_reduces_to_bottle_recommender(conn, record_id):
    for _ in range(6):
        add_flight(conn, record_id, "EBS")
    for _ in range(2):
        add_flight(conn, record_id, "BES")
    for _ in range(4):
        add_flight(conn, record_id, "BSE")
    assert scoreboard.gate1(conn).recommendation == "bottle_recommender"


def test_fail_with_e_not_beating_s_freezes_as_logbook(conn, record_id):
    for _ in range(12):
        add_flight(conn, record_id, "SBE")
    g = scoreboard.gate1(conn)
    assert g.status == "fail" and g.recommendation == "freeze_logbook"


def test_gate_judges_only_the_first_twelve_flights(conn, record_id):
    passing_twelve(conn, record_id)
    for _ in range(8):
        add_flight(conn, record_id, "SBE")  # later losses cannot change the verdict
    g = scoreboard.gate1(conn)
    assert g.status == "pass"
    assert scoreboard.running_win_rate(conn) == pytest.approx(7 / 20)


def test_duplicate_unranked_and_excluded_flights_do_not_count(conn, record_id):
    add_flight(conn, record_id, "EBD", duplicate=True)
    add_flight(conn, record_id, "EBS", rank=False)
    add_flight(conn, record_id, "EBS", excluded=True)
    add_flight(conn, record_id, "EBS")
    assert scoreboard.gate1(conn).n == 1


def test_running_win_rate_is_none_without_flights(conn):
    assert scoreboard.running_win_rate(conn) is None


# --- noise gate ---------------------------------------------------------------


def test_noise_gate_is_pending_until_three_duplicate_flights(conn, record_id):
    add_flight(conn, record_id, "BED", duplicate=True)  # B first, D last: far apart
    add_flight(conn, record_id, "BED", duplicate=True)
    n = scoreboard.noise_gate(conn)
    assert n.n_duplicates == 2 and n.noisy is False


def test_noise_gate_flags_when_identical_glasses_are_ranked_far_apart(conn, record_id):
    for _ in range(3):
        add_flight(conn, record_id, "BED", duplicate=True)  # identical glasses first and last
    n = scoreboard.noise_gate(conn)
    assert (n.n_duplicates, n.n_far, n.noisy) == (3, 3, True)


def test_noise_gate_is_quiet_when_identical_glasses_are_adjacent(conn, record_id):
    for _ in range(3):
        add_flight(conn, record_id, "BDE", duplicate=True)
    n = scoreboard.noise_gate(conn)
    assert (n.n_far, n.noisy) == (0, False)


def test_noise_gate_needs_more_than_half_far(conn, record_id):
    add_flight(conn, record_id, "BED", duplicate=True)
    add_flight(conn, record_id, "BDE", duplicate=True)
    add_flight(conn, record_id, "BDE", duplicate=True)
    add_flight(conn, record_id, "BED", duplicate=True)
    n = scoreboard.noise_gate(conn)
    assert (n.n_duplicates, n.n_far, n.noisy) == (4, 2, False)  # exactly half is not "more than half"


# --- results.tsv --------------------------------------------------------------


def test_results_row_is_tab_separated_with_header(tmp_path):
    path = tmp_path / "results.tsv"
    scoreboard.append_results_row(path, "abc1234", 0.58, "keep", "gate1 snapshot")
    scoreboard.append_results_row(path, "def5678", 0.41, "discard", "challenger: smoke exponent")
    lines = path.read_text().splitlines()
    assert lines[0] == "commit\tmetric_value\tstatus\tdescription"
    assert lines[1] == "abc1234\t0.58\tkeep\tgate1 snapshot"
    assert lines[2].split("\t")[2] == "discard"


def test_results_row_rejects_bad_status_and_tabs(tmp_path):
    path = tmp_path / "results.tsv"
    with pytest.raises(ValueError):
        scoreboard.append_results_row(path, "abc", 0.5, "maybe", "x")
    with pytest.raises(ValueError):
        scoreboard.append_results_row(path, "abc", 0.5, "keep", "has\ttab")
