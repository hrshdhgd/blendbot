import json
import random

import pytest

from blendbot import store
from blendbot.config import EngineConfig
from blendbot.engine import DIMS
from blendbot.service import BlendService

USER = 42
CFG = EngineConfig()


def profile(**dims):
    p = {d: 2.0 for d in DIMS}
    p.update(dims)
    return p


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    store.add_bottle(c, "Hot", profile(heat=4.0, body=3.0, sweet_vanilla=3.0), "tasted")
    store.add_bottle(c, "Thin", profile(heat=0.0, body=1.0, sweet_vanilla=1.0), "tasted")
    # The exact 40/60 mix of Hot and Thin: a "taste like Ref" goal the engine can hit.
    store.add_bottle(c, "Ref", profile(heat=1.6, body=1.8, sweet_vanilla=1.8), "tasted")
    yield c
    c.close()


@pytest.fixture
def fresh():
    c = store.connect(":memory:")
    yield c
    c.close()


def make(conn, **kwargs):
    kwargs.setdefault("duplicate_rate", 0.0)
    kwargs.setdefault("rng", random.Random(3))
    return BlendService(conn, allowed_user_id=USER, cfg=CFG, **kwargs)


def text_of(replies):
    return "\n".join(r.text for r in replies)


def data_of(replies):
    return [b.data for r in replies for row in r.buttons for b in row]


def glass_codes(conn, flight_id):
    return {
        r["arm"]: r["code"]
        for r in conn.execute("SELECT arm, code FROM glasses WHERE flight_id = ?", (flight_id,))
    }


def start_flight(svc, conn):
    replies = svc.command(USER, "flight", 'like "Ref"')
    fid = conn.execute("SELECT MAX(id) FROM flights").fetchone()[0]
    return replies, fid


def rank_flight(svc, conn, fid, order):
    """order: arms best to worst, e.g. 'ESB'. Taps the codes in that order; returns last replies."""
    codes = glass_codes(conn, fid)
    replies = []
    for arm in order:
        replies = svc.callback(USER, f"r:{fid}:{codes[arm]}")
    return replies


# --- access control -----------------------------------------------------------


def test_other_users_get_no_reply_and_change_nothing(conn):
    svc = make(conn)
    assert svc.command(7, "bottles", "") == []
    assert svc.command(7, "profile", "Sneaky") == []
    assert svc.text(7, "hello") == []
    assert svc.callback(7, "p:1") == []
    assert store.latest_bottle(conn, "Sneaky") is None


# --- /profile -------------------------------------------------------------------


def test_profile_asks_the_first_dimension_with_buttons_and_anchors(conn):
    svc = make(conn)
    replies = svc.command(USER, "profile", "New Rye")
    assert "New Rye" in text_of(replies) and "1/6" in text_of(replies)
    assert {"p:0", "p:1", "p:2", "p:3", "p:4", "p:x"} <= set(data_of(replies))
    assert "p:b" not in data_of(replies)  # nothing to go back to yet


def test_profile_without_a_name_explains_usage(conn):
    assert "/profile" in text_of(make(conn).command(USER, "profile", ""))


def test_profile_flow_saves_a_tasted_bottle(conn):
    svc = make(conn)
    svc.command(USER, "profile", "New Rye")
    for _ in range(len(DIMS) - 1):
        svc.callback(USER, "p:2")
    done = svc.callback(USER, "p:3")
    assert "Saved" in text_of(done)
    bottle = store.latest_bottle(conn, "New Rye")
    assert bottle.tier == "measured"
    assert bottle.profile[DIMS[-1]] == 3


def test_profile_cant_tell_is_saved_as_unknown_and_reported(conn):
    svc = make(conn)
    svc.command(USER, "profile", "New Rye")
    svc.callback(USER, "p:x")
    for _ in range(len(DIMS) - 1):
        last = svc.callback(USER, "p:2")
    assert store.latest_bottle(conn, "New Rye").profile[DIMS[0]] is None
    assert DIMS[0] in text_of(last)


def test_profile_back_lets_you_change_the_previous_answer(conn):
    svc = make(conn)
    svc.command(USER, "profile", "New Rye")
    svc.callback(USER, "p:3")
    again = svc.callback(USER, "p:b")
    assert "1/6" in text_of(again)
    svc.callback(USER, "p:1")
    for _ in range(len(DIMS) - 1):
        svc.callback(USER, "p:2")
    assert store.latest_bottle(conn, "New Rye").profile[DIMS[0]] == 1


def test_existing_llm_guess_is_offered_as_a_suggestion_but_needs_confirming(conn):
    store.add_bottle(conn, "Mystery", {d: 3.0 for d in DIMS}, "llm_guess")
    svc = make(conn)
    first = svc.command(USER, "profile", "Mystery")
    assert "p:s" in data_of(first)
    assert store.latest_bottle(conn, "Mystery").tier == "llm_guess"  # not yet confirmed
    for _ in DIMS:
        svc.callback(USER, "p:s")
    assert store.latest_bottle(conn, "Mystery").tier == "measured"


def test_profile_callbacks_without_a_session_are_harmless(conn):
    reply = make(conn).callback(USER, "p:2")
    assert "/profile" in text_of(reply)


# --- /bottles -------------------------------------------------------------------


def test_bottles_lists_names_and_flags_unconfirmed_guesses(conn):
    store.add_bottle(conn, "Mystery", {d: 3.0 for d in DIMS}, "llm_guess")
    text = text_of(make(conn).command(USER, "bottles", ""))
    assert "Hot" in text and "Thin" in text
    assert "Mystery" in text and "unconfirmed" in text.lower()


def test_bottles_on_an_empty_database_points_at_profile(fresh):
    assert "/profile" in text_of(make(fresh).command(USER, "bottles", ""))


# --- /blend ---------------------------------------------------------------------


BLEND_ARGS = '"Hot" "Thin" like "Ref"'


def test_blend_replies_with_a_suggestion_an_explanation_and_star_buttons(conn):
    replies = make(conn).command(USER, "blend", BLEND_ARGS)
    text = text_of(replies)
    assert "Suggested blend" in text and "Hot" in text and "Thin" in text
    assert "/flight" in text  # nudges toward the blind test
    assert any(d.startswith("s:") for d in data_of(replies))
    assert conn.execute("SELECT COUNT(*) FROM blend_records").fetchone()[0] == 1


def test_free_text_goes_through_the_same_path(conn):
    svc = make(conn, json_llm=lambda p: json.dumps(
        {"bottles": ["hot", "thin"], "goal": "like:Ref"}
    ))
    assert "Suggested blend" in text_of(svc.text(USER, "mix my hot and thin to taste like Ref"))


def test_a_failing_llm_falls_back_to_the_rigid_syntax(conn):
    def boom(prompt):
        raise TimeoutError()

    svc = make(conn, json_llm=boom)
    assert "Suggested blend" in text_of(svc.command(USER, "blend", BLEND_ARGS))


def test_unparseable_text_explains_the_rigid_syntax(conn):
    text = text_of(make(conn).text(USER, "make me something nice"))
    assert '/blend "' in text


def test_unknown_bottle_is_sent_to_profile_onboarding(conn):
    replies = make(conn).command(USER, "blend", '"Hot" "Mystery"')
    assert "Mystery" in text_of(replies) and "/profile" in text_of(replies)
    assert conn.execute("SELECT COUNT(*) FROM blend_records").fetchone()[0] == 0


def test_ambiguous_bottle_names_are_listed(conn):
    store.add_bottle(conn, "Jim Beam White", profile(), "tasted")
    store.add_bottle(conn, "Jim Beam Black", profile(), "tasted")
    text = text_of(make(conn).command(USER, "blend", '"Jim Beam" "Hot"'))
    assert "Jim Beam White" in text and "Jim Beam Black" in text


def test_blend_says_so_when_no_blend_beats_the_best_single_bottle(conn):
    store.add_bottle(conn, "Same1", profile(), "tasted")
    store.add_bottle(conn, "Same2", profile(), "tasted")
    text = text_of(make(conn).command(USER, "blend", '"Same1" "Same2"'))
    assert "No blend beats" in text


def test_unknown_reference_bottle_is_reported(conn):
    text = text_of(make(conn).command(USER, "blend", '"Hot" "Thin" like "Nope"'))
    assert "Nope" in text and conn.execute("SELECT COUNT(*) FROM blend_records").fetchone()[0] == 0


def test_unblinded_star_rating_is_stored_but_excluded_from_evaluation(conn):
    svc = make(conn)
    replies = svc.command(USER, "blend", BLEND_ARGS)
    star = next(d for d in data_of(replies) if d.startswith("s:") and d.endswith(":4"))
    reply = svc.callback(USER, star)
    row = conn.execute("SELECT stars, excluded_from_eval FROM ratings").fetchone()
    assert (row["stars"], row["excluded_from_eval"]) == (4, 1)
    assert "doesn't count" in text_of(reply)


# --- /flight --------------------------------------------------------------------


def test_flight_shows_codes_and_pours_but_not_which_glass_is_which(conn):
    svc = make(conn)
    replies, fid = start_flight(svc, conn)
    text = text_of(replies)
    for code in glass_codes(conn, fid).values():
        assert code in text
    assert "ml" in text and "Hot" in text
    lowered = text.lower()
    for leak in ("engine", "suggested blend", "best single", "equal split", "split"):
        assert leak not in lowered
    assert sorted(d.split(":")[2] for d in data_of(replies) if d.startswith("r:")) == sorted(
        glass_codes(conn, fid).values()
    )


def test_the_reference_bottle_is_never_a_candidate_for_its_own_goal(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    rec = store.get_blend_record(conn, 1)
    for p in rec["proposals"]:
        assert "Ref" not in p["bottles"]


def test_ranking_happens_in_taps_and_only_then_is_everything_revealed(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    codes = glass_codes(conn, fid)
    mid = svc.callback(USER, f"r:{fid}:{codes['E']}")
    assert "1st" in text_of(mid) and "Engine" not in text_of(mid)
    svc.callback(USER, f"r:{fid}:{codes['B']}")
    final = svc.callback(USER, f"r:{fid}:{codes['S']}")
    text = text_of(final)
    assert "Engine blend" in text and "Best single bottle" in text and "Split" in text
    assert "Suggested blend" in text  # the explanation arrives after ranking
    assert conn.execute("SELECT ranked, revealed FROM flights").fetchone()[:] == (1, 1)


def test_tapping_the_same_glass_twice_does_not_double_count(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    codes = glass_codes(conn, fid)
    svc.callback(USER, f"r:{fid}:{codes['E']}")
    svc.callback(USER, f"r:{fid}:{codes['E']}")
    assert conn.execute("SELECT ranked FROM flights").fetchone()[0] == 0


def test_a_ranked_flight_cannot_be_ranked_again(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    rank_flight(svc, conn, fid, "ESB")
    again = svc.callback(USER, f"r:{fid}:{glass_codes(conn, fid)['E']}")
    assert "already" in text_of(again).lower()


def test_unknown_flight_callbacks_do_not_crash(conn):
    reply = make(conn).callback(USER, "r:999:ABC")
    assert reply and "isn't available" in text_of(reply)


def test_duplicate_flights_reveal_the_repeated_glass(conn):
    svc = make(conn, duplicate_rate=1.0)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "EBD")
    assert "Duplicate" in text_of(final)


def test_flight_needs_two_scored_bottles(fresh):
    store.add_bottle(fresh, "Only", profile(), "tasted")
    assert "/profile" in text_of(make(fresh).command(USER, "flight", ""))


def test_unconfirmed_guesses_are_not_used_in_flights(conn):
    store.add_bottle(conn, "Guess", profile(), "llm_guess")
    svc = make(conn)
    start_flight(svc, conn)
    rec = store.get_blend_record(conn, 1)
    assert all("Guess" not in p["bottles"] for p in rec["proposals"])


def test_flight_says_so_when_nothing_beats_the_best_bottle(fresh):
    store.add_bottle(fresh, "Same1", profile(), "tasted")
    store.add_bottle(fresh, "Same2", profile(), "tasted")
    text = text_of(make(fresh).command(USER, "flight", ""))
    assert "No blend beats" in text
    assert fresh.execute("SELECT COUNT(*) FROM flights").fetchone()[0] == 0


def test_bad_flight_goal_is_explained(conn):
    assert "goal" in text_of(make(conn).command(USER, "flight", "tastier")).lower()


# --- explanation feedback and low ratings ----------------------------------------


def test_explanation_match_question_is_asked_after_a_standard_flight(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "ESB")
    match = [d for d in data_of(final) if d.startswith("m:")]
    assert len(match) == 2
    svc.callback(USER, next(d for d in match if d.endswith(":n")))
    row = conn.execute("SELECT prose_match, explanation_mode FROM ratings").fetchone()
    assert (row["prose_match"], row["explanation_mode"]) == (0, "template")


def test_no_low_rating_prompt_when_the_engine_blend_is_not_last(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "ESB")
    assert not any(d.startswith("d:") for d in data_of(final))


def test_engine_blend_ranked_last_asks_which_dimension_was_off(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "BSE")
    dims = [d for d in data_of(final) if d.startswith("d:")]
    assert len(dims) == 5  # four dimensions plus "none"
    assert any(d.endswith(":none") for d in dims)


def test_dimension_and_direction_are_stored_as_a_rating(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "BSE")
    pick = next(d for d in data_of(final) if d.startswith("d:") and not d.endswith(":none"))
    _, rid, dim = pick.split(":")
    direction_prompt = svc.callback(USER, pick)
    much = next(d for d in data_of(direction_prompt) if d.endswith(":much"))
    svc.callback(USER, much)
    row = conn.execute("SELECT dimension, direction FROM ratings").fetchone()
    assert (row["dimension"], row["direction"]) == (dim, "too_much")


def test_just_an_off_night_is_recorded_without_blaming_a_dimension(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    final = rank_flight(svc, conn, fid, "BSE")
    svc.callback(USER, next(d for d in data_of(final) if d.endswith(":none")))
    row = conn.execute("SELECT dimension, tags_json FROM ratings").fetchone()
    assert row["dimension"] is None and "off_night" in json.loads(row["tags_json"])


# --- /scoreboard and /history -----------------------------------------------------


def test_scoreboard_starts_pending(conn):
    text = text_of(make(conn).command(USER, "scoreboard", ""))
    assert "pending" in text and "0 of 12" in text


def test_scoreboard_counts_ranked_flights(conn):
    svc = make(conn)
    _, fid = start_flight(svc, conn)
    rank_flight(svc, conn, fid, "ESB")
    text = text_of(svc.command(USER, "scoreboard", ""))
    assert "1 of 12" in text and "100%" in text


def test_history_is_empty_at_first_then_lists_flights(conn):
    svc = make(conn)
    assert "No flights yet" in text_of(svc.command(USER, "history", ""))
    _, fid = start_flight(svc, conn)
    rank_flight(svc, conn, fid, "ESB")
    text = text_of(svc.command(USER, "history", ""))
    assert f"#{fid}" in text and "E ranked 1st" in text


def test_help_lists_the_commands(conn):
    text = text_of(make(conn).command(USER, "help", ""))
    for cmd in ("/flight", "/profile", "/bottles", "/blend", "/scoreboard", "/history"):
        assert cmd in text


# --- guess-then-confirm profiling ---------------------------------------------------------

GUESS = dict(zip(DIMS, [3, 0, 2, 1, 4, 2], strict=True))


def llm_returning(payload):
    calls = []

    def provider(prompt):
        calls.append(prompt)
        return payload if isinstance(payload, str) else json.dumps(payload)

    provider.calls = calls
    return provider


def test_profiling_a_new_bottle_offers_the_ai_guess_as_labelled_suggestions(fresh):
    svc = make(fresh, json_llm=llm_returning(GUESS))
    first = svc.command(USER, "profile", "Buffalo Trace")
    text = text_of(first)
    assert "p:s" in data_of(first)
    assert f"Suggested guess: {GUESS[DIMS[0]]}" in text
    assert "AI" in text and "not measurements" in text
    # The guess is kept, but at a tier the engine will not rank.
    assert store.latest_bottle(fresh, "Buffalo Trace").tier == "llm_guess"


def test_confirming_every_suggestion_saves_the_guess_as_the_users_own_profile(fresh):
    svc = make(fresh, json_llm=llm_returning(GUESS))
    svc.command(USER, "profile", "Buffalo Trace")
    for _ in DIMS:
        done = svc.callback(USER, "p:s")
    assert "Saved" in text_of(done)
    bottle = store.latest_bottle(fresh, "Buffalo Trace")
    assert bottle.tier == "measured"
    assert {d: bottle.profile[d] for d in DIMS} == GUESS


def test_the_user_can_override_a_suggestion(fresh):
    svc = make(fresh, json_llm=llm_returning(GUESS))
    svc.command(USER, "profile", "Buffalo Trace")
    svc.callback(USER, "p:0")  # overrides the suggested 3 on the first dimension
    for _ in DIMS[1:]:
        svc.callback(USER, "p:s")
    assert store.latest_bottle(fresh, "Buffalo Trace").profile[DIMS[0]] == 0


@pytest.mark.parametrize(
    "provider",
    [None, llm_returning("garbage"), llm_returning({d: None for d in DIMS})],
    ids=["no-llm", "unusable-answer", "model-does-not-know-it"],
)
def test_without_a_usable_guess_profiling_is_the_plain_manual_flow(fresh, provider):
    svc = make(fresh, json_llm=provider)
    first = svc.command(USER, "profile", "Mystery Brew")
    assert "p:s" not in data_of(first)
    assert "AI" not in text_of(first)
    assert store.latest_bottle(fresh, "Mystery Brew") is None  # nothing stored until you answer


def test_re_profiling_an_already_tasted_bottle_does_not_ask_the_ai(conn):
    provider = llm_returning(GUESS)
    svc = make(conn, json_llm=provider)
    first = svc.command(USER, "profile", "Hot")
    assert provider.calls == []
    assert "p:s" not in data_of(first)
