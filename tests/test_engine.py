import time

import pytest

from blendbot.config import EngineConfig
from blendbot.engine import (
    DIMS,
    PRESETS,
    Bottle,
    Goal,
    goal_from_bottle,
    mix,
    rank_blends,
    ratio_grid,
    score,
)


def bottle(name, tier="measured", **dims):
    profile = {d: 2.0 for d in DIMS}
    profile.update(dims)
    return Bottle(name=name, profile=profile, tier=tier)


CFG = EngineConfig()


# --- ratio grid ---------------------------------------------------------------


def test_default_cap_lets_one_bottle_dominate_a_two_bottle_blend():
    assert CFG.max_share == 80 and CFG.min_share == 10
    assert max(max(r) for r in ratio_grid(2, CFG)) == 80


def test_ratio_grid_two_bottles_respects_cap_and_floor():
    grid = ratio_grid(2, CFG)
    assert (50, 50) in grid
    assert (40, 60) in grid and (60, 40) in grid
    assert (80, 20) in grid and (20, 80) in grid  # the cap is 80%
    assert (85, 15) not in grid and (90, 10) not in grid
    assert all(sum(r) == 100 for r in grid)
    assert all(CFG.min_share <= s <= CFG.max_share for r in grid for s in r)
    assert all(s % CFG.step == 0 for r in grid for s in r)


def test_ratio_grid_three_bottles_has_no_share_under_floor():
    grid = ratio_grid(3, CFG)
    assert (60, 30, 10) in grid
    assert (80, 10, 10) in grid  # exactly at the cap
    assert (85, 10, 5) not in grid  # over cap and under floor
    assert (5, 45, 50) not in grid  # under floor
    assert all(sum(r) == 100 for r in grid)


# --- mixing -------------------------------------------------------------------


def test_mix_of_a_bottle_with_itself_is_that_bottle():
    a = bottle("A", smoke=3.0, heat=1.0)
    out = mix([a, a, a], (20, 30, 50))
    for d in DIMS:
        assert out[d] == pytest.approx(a.profile[d])


def test_mix_is_weighted_average():
    a = bottle("A", heat=4.0)
    b = bottle("B", heat=0.0)
    assert mix([a, b], (25, 75))["heat"] == pytest.approx(1.0)


def test_mix_unknown_dimension_stays_unknown_never_zero():
    a = bottle("A", heat=None)
    b = bottle("B", heat=0.0)
    out = mix([a, b], (50, 50))
    assert out["heat"] is None


# --- scoring ------------------------------------------------------------------


def test_score_perfect_match_is_zero_and_farther_is_lower():
    goal = Goal(target={"heat": 0.0, "body": 3.0})
    perfect = bottle("P", heat=0.0, body=3.0)
    off = bottle("O", heat=2.0, body=3.0)
    assert score(perfect.profile, goal) == pytest.approx(0.0)
    assert score(off.profile, goal) < score(perfect.profile, goal)


def test_score_is_none_when_a_goal_dimension_is_unknown():
    goal = Goal(target={"heat": 0.0})
    assert score(bottle("U", heat=None).profile, goal) is None


def test_score_respects_weights():
    goal = Goal(target={"heat": 0.0, "body": 4.0}, weights={"heat": 3.0, "body": 1.0})
    heat_off = bottle("H", heat=2.0, body=4.0)
    body_off = bottle("B", heat=0.0, body=2.0)
    assert score(heat_off.profile, goal) < score(body_off.profile, goal)


def test_goal_from_bottle_targets_its_known_dimensions():
    ref = bottle("Ref", smoke=None, heat=1.0)
    goal = goal_from_bottle(ref)
    assert "smoke" not in goal.target
    assert goal.target["heat"] == 1.0


def test_presets_use_known_dimensions_and_smoother_wants_low_heat():
    assert set(PRESETS) >= {"smoother", "smokier", "fruitier", "sweeter", "balanced"}
    for goal in PRESETS.values():
        assert set(goal.target) <= set(DIMS)
    assert PRESETS["smoother"].target["heat"] == 0.0


# --- ranking ------------------------------------------------------------------


def complementary_pair():
    # Hot but sweet vs. smooth but thin: a mix should beat both on "smoother".
    hot = bottle("Hot", heat=4.0, body=3.0, sweet_vanilla=3.0)
    thin = bottle("Thin", heat=0.0, body=1.0, sweet_vanilla=1.0)
    return hot, thin


def test_rank_blends_finds_a_blend_that_beats_the_best_single_bottle():
    hot, thin = complementary_pair()
    goal = Goal(target={"heat": 1.0, "body": 2.0, "sweet_vanilla": 2.0})
    result = rank_blends([hot, thin], goal, CFG)
    assert result.proposals, "a blend should beat both singles here"
    top = result.proposals[0]
    assert sum(top.shares) == 100
    assert set(top.bottles) == {"Hot", "Thin"}
    assert top.score > result.best_single_score + CFG.margin


def test_rank_blends_returns_no_proposals_when_blending_cannot_help():
    a = bottle("A")
    b = bottle("B")  # identical profiles: every blend equals the single bottle
    result = rank_blends([a, b], Goal(target={"heat": 1.0}), CFG)
    assert result.proposals == []
    assert result.best_single_name in {"A", "B"}


def test_rank_blends_orders_by_score_and_limits_to_top_n():
    hot, thin = complementary_pair()
    mid = bottle("Mid", heat=2.0, body=2.0, sweet_vanilla=2.0)
    goal = Goal(target={"heat": 0.5, "body": 3.0, "sweet_vanilla": 3.0})
    result = rank_blends([hot, thin, mid], goal, CFG)
    scores = [p.score for p in result.proposals]
    assert scores == sorted(scores, reverse=True)
    assert len(result.proposals) <= CFG.top_n


def test_rank_blends_never_exceeds_the_component_cap():
    hot, thin = complementary_pair()
    goal = Goal(target={"heat": 0.0, "body": 1.0, "sweet_vanilla": 1.0})
    for p in rank_blends([hot, thin], goal, CFG).proposals:
        assert max(p.shares) <= CFG.max_share


def test_rank_blends_proposals_are_distinct():
    hot, thin = complementary_pair()
    mid = bottle("Mid", heat=2.0, body=2.0, sweet_vanilla=2.0)
    goal = Goal(target={"heat": 0.5, "body": 3.0, "sweet_vanilla": 3.0})
    props = rank_blends([hot, thin, mid], goal, CFG).proposals
    for i, p in enumerate(props):
        for q in props[i + 1 :]:
            same_set = sorted(p.bottles) == sorted(q.bottles)
            if same_set:
                by_name = dict(zip(q.bottles, q.shares))
                close = all(abs(s - by_name[n]) < 10 for n, s in zip(p.bottles, p.shares))
                assert not close


def test_unknown_dimension_bottle_never_wins_a_blend():
    hot, thin = complementary_pair()
    unknown_twin = Bottle("Unknown", {**thin.profile, "heat": None}, "measured")
    goal = Goal(target={"heat": 1.0, "body": 2.0, "sweet_vanilla": 2.0})
    result = rank_blends([hot, thin, unknown_twin], goal, CFG)
    for p in result.proposals:
        assert "Unknown" not in p.bottles


def test_llm_guess_bottles_are_excluded_from_ranking():
    hot, thin = complementary_pair()
    guess = Bottle("Guess", {**thin.profile}, "llm_guess")
    goal = Goal(target={"heat": 1.0, "body": 2.0, "sweet_vanilla": 2.0})
    result = rank_blends([hot, thin, guess], goal, CFG)
    for p in result.proposals:
        assert "Guess" not in p.bottles
    assert "Guess" not in result.eligible_names


def test_rank_blends_needs_at_least_two_eligible_bottles():
    only = bottle("Only")
    result = rank_blends([only], Goal(target={"heat": 1.0}), CFG)
    assert result.proposals == []


def test_ranking_is_deterministic():
    hot, thin = complementary_pair()
    goal = Goal(target={"heat": 1.0, "body": 2.0, "sweet_vanilla": 2.0})
    first = rank_blends([hot, thin], goal, CFG)
    second = rank_blends([hot, thin], goal, CFG)
    assert first == second


def test_full_search_over_six_bottles_is_fast():
    import random

    rng = random.Random(7)
    bottles = [
        bottle(f"B{i}", **{d: rng.uniform(0, 4) for d in DIMS}) for i in range(6)
    ]
    goal = PRESETS["balanced"]
    start = time.perf_counter()
    rank_blends(bottles, goal, CFG)
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"search took {elapsed:.3f}s"
