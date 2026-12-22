import pytest

from blendbot import profile as prof
from blendbot import store
from blendbot.engine import DIMS


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    yield c
    c.close()


def fill(session, value=2):
    while not session.done:
        session.answer(value)


# --- anchors ------------------------------------------------------------------


def test_every_dimension_has_an_anchor_for_each_score_zero_to_four():
    for dim in DIMS:
        assert set(prof.ANCHORS[dim]) == {0, 1, 2, 3, 4}
        assert all(prof.ANCHORS[dim][s] for s in range(5))


def test_heat_anchors_match_the_plan():
    assert "water" in prof.ANCHORS["heat"][0].lower()
    assert "throat" in prof.ANCHORS["heat"][4].lower()


def test_anchor_kit_covers_the_dimensions_with_no_reference_data():
    covered = {item["dimension"] for item in prof.ANCHOR_KIT}
    assert {"sweet_vanilla", "oak", "heat"} <= covered
    assert all(item["reference"] for item in prof.ANCHOR_KIT)


# --- session flow -------------------------------------------------------------


def test_session_asks_one_dimension_at_a_time_in_order():
    s = prof.ProfileSession("Jim Beam White")
    asked = []
    while not s.done:
        q = s.current()
        asked.append(q["dimension"])
        assert q["anchors"] == prof.ANCHORS[q["dimension"]]
        s.answer(1)
    assert asked == list(DIMS)


def test_answers_must_be_integers_zero_to_four_or_none():
    s = prof.ProfileSession("X")
    for bad in (-1, 5, 2.5, "3"):
        with pytest.raises(ValueError):
            s.answer(bad)
    s.answer(None)  # "can't tell" is allowed


def test_cant_tell_is_stored_as_unknown_not_zero():
    s = prof.ProfileSession("X")
    s.answer(None)
    s.answer(3)
    fill(s)
    profile = s.to_profile()
    assert profile[DIMS[0]] is None
    assert profile[DIMS[1]] == 3


def test_incomplete_session_cannot_be_turned_into_a_profile():
    s = prof.ProfileSession("X")
    s.answer(2)
    with pytest.raises(ValueError):
        s.to_profile()


def test_back_lets_the_user_correct_the_previous_answer():
    s = prof.ProfileSession("X")
    s.answer(4)
    s.back()
    assert s.current()["dimension"] == DIMS[0]
    s.answer(1)
    fill(s)
    assert s.to_profile()[DIMS[0]] == 1


def test_back_at_the_first_question_is_a_no_op():
    s = prof.ProfileSession("X")
    s.back()
    assert s.current()["dimension"] == DIMS[0]


# --- LLM guess must be confirmed ------------------------------------------------


def test_prefill_is_shown_as_a_suggestion_but_not_applied_automatically():
    guess = {d: 3 for d in DIMS}
    s = prof.ProfileSession("X", prefill=guess)
    assert s.current()["suggested"] == 3
    s.answer(1)  # user disagrees and overrides
    fill(s)
    assert s.to_profile()[DIMS[0]] == 1


def test_confirming_a_suggestion_records_it_as_the_users_answer():
    s = prof.ProfileSession("X", prefill={d: 3 for d in DIMS})
    s.confirm_suggestion()
    fill(s)
    assert s.to_profile()[DIMS[0]] == 3


def test_confirm_suggestion_without_a_prefill_is_an_error():
    s = prof.ProfileSession("X")
    with pytest.raises(ValueError):
        s.confirm_suggestion()


def test_session_without_prefill_has_no_suggestion():
    assert prof.ProfileSession("X").current()["suggested"] is None


# --- saving -------------------------------------------------------------------


def test_save_writes_a_tasted_bottle_version(conn):
    s = prof.ProfileSession("Jim Beam White")
    s.answer(None)
    fill(s, 3)
    prof.save(conn, s)
    b = store.latest_bottle(conn, "Jim Beam White")
    assert b.tier == "measured"
    assert b.profile[DIMS[0]] is None
    assert b.profile[DIMS[1]] == 3


def test_save_refuses_an_unfinished_session(conn):
    s = prof.ProfileSession("X")
    with pytest.raises(ValueError):
        prof.save(conn, s)


def test_unconfirmed_guess_is_stored_with_the_llm_guess_tier(conn):
    prof.save_unconfirmed_guess(conn, "Mystery", {d: 2 for d in DIMS})
    assert store.latest_bottle(conn, "Mystery").tier == "llm_guess"


def test_saving_after_a_guess_adds_a_new_measured_version(conn):
    prof.save_unconfirmed_guess(conn, "Mystery", {d: 2 for d in DIMS})
    s = prof.ProfileSession("Mystery")
    fill(s, 1)
    prof.save(conn, s)
    assert store.latest_bottle(conn, "Mystery").tier == "measured"
    assert len(store.bottle_versions(conn, "Mystery")) == 2


# --- low-confidence reporting -------------------------------------------------


def test_low_confidence_lists_unknown_dimensions(conn):
    s = prof.ProfileSession("X")
    s.answer(None)
    fill(s, 2)
    prof.save(conn, s)
    assert prof.low_confidence_dims(conn, "X") == [DIMS[0]]


def test_low_confidence_flags_every_dimension_of_an_unconfirmed_guess(conn):
    prof.save_unconfirmed_guess(conn, "Mystery", {d: 2 for d in DIMS})
    assert prof.low_confidence_dims(conn, "Mystery") == list(DIMS)


def test_low_confidence_is_empty_for_a_fully_tasted_bottle(conn):
    s = prof.ProfileSession("X")
    fill(s, 2)
    prof.save(conn, s)
    assert prof.low_confidence_dims(conn, "X") == []


def test_low_confidence_for_unknown_bottle_is_an_error(conn):
    with pytest.raises(KeyError):
        prof.low_confidence_dims(conn, "ghost")


def test_session_index_tracks_progress_and_back():
    s = prof.ProfileSession("X")
    assert s.index == 0
    s.answer(1)
    s.answer(2)
    assert s.index == 2
    s.back()
    assert s.index == 1
