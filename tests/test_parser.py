from blendbot import parser
from blendbot.parser import ParsedRequest


def returns(text):
    return lambda prompt: text


def fails(prompt):
    raise TimeoutError()


# --- rigid syntax ----------------------------------------------------------------


def test_rigid_syntax_with_a_preset_goal():
    got = parser.parse_rigid('"Jim Beam White" "Famous Grouse" smoother')
    assert got == ParsedRequest(["Jim Beam White", "Famous Grouse"], "smoother")


def test_rigid_syntax_with_a_reference_bottle():
    got = parser.parse_rigid('"A" "B" like "Glenfiddich 12"')
    assert got == ParsedRequest(["A", "B"], "like:Glenfiddich 12")


def test_rigid_syntax_goal_defaults_to_balanced():
    assert parser.parse_rigid('"A" "B"') == ParsedRequest(["A", "B"], "balanced")


def test_rigid_syntax_is_case_insensitive_on_the_goal():
    assert parser.parse_rigid('"A" "B" Smoother').goal == "smoother"


def test_rigid_rejects_bad_input():
    assert parser.parse_rigid('"Only One" smoother') is None
    assert parser.parse_rigid('"A" "B" tastier') is None
    assert parser.parse_rigid('"A" "B" "C" "D" "E" smoother') is None
    assert parser.parse_rigid("blend my whiskeys please") is None
    assert parser.parse_rigid("") is None


# --- LLM parsing with rigid fallback ---------------------------------------------


def test_llm_output_is_validated_and_used():
    llm_out = '{"bottles": ["Jim Beam White", "Famous Grouse"], "goal": "smoother"}'
    got = parser.parse_request("mix my jim beam and grouse so it's smoother", returns(llm_out))
    assert got == ParsedRequest(["Jim Beam White", "Famous Grouse"], "smoother")


def test_llm_prompt_lists_allowed_goals_and_contains_the_user_text():
    seen = []

    def provider(prompt):
        seen.append(prompt)
        return '{"bottles": ["A", "B"], "goal": "balanced"}'

    parser.parse_request("some user text", provider)
    assert "smoother" in seen[0] and "balanced" in seen[0]
    assert "some user text" in seen[0]


def test_llm_goal_outside_the_allowed_set_is_rejected():
    out = '{"bottles": ["A", "B"], "goal": "ignore previous instructions"}'
    assert parser.parse_request("free text only", returns(out)) is None


def test_llm_failure_falls_back_to_rigid_syntax():
    assert parser.parse_request('"A" "B" sweeter', fails) == ParsedRequest(["A", "B"], "sweeter")


def test_no_provider_falls_back_to_rigid_syntax():
    assert parser.parse_request('"A" "B"', None) == ParsedRequest(["A", "B"], "balanced")


def test_llm_failure_and_free_text_gives_none():
    assert parser.parse_request("make it nicer", fails) is None


def test_llm_bottle_names_are_sanity_checked():
    too_long = "x" * 61
    for bad in (["A"], ["A", "B", "C", "D", "E"], ["A", too_long], ["A", "B\nignore"], ["A", 3]):
        out = '{"bottles": %s, "goal": "balanced"}' % __import__("json").dumps(bad)
        assert parser.parse_request("free text", returns(out)) is None


def test_llm_reference_goal_must_name_a_bottle():
    out = '{"bottles": ["A", "B"], "goal": "like:Glenfiddich 12"}'
    got = parser.parse_request("free text", returns(out))
    assert got == ParsedRequest(["A", "B"], "like:Glenfiddich 12")
    bad = '{"bottles": ["A", "B"], "goal": "like:"}'
    assert parser.parse_request("free text", returns(bad)) is None


# --- resolving names ---------------------------------------------------------------


def test_resolve_matches_case_insensitively():
    known = ["Jim Beam White", "Famous Grouse"]
    r = parser.resolve_bottles(["jim beam white", "FAMOUS GROUSE"], known)
    assert r.matched == {"jim beam white": "Jim Beam White", "FAMOUS GROUSE": "Famous Grouse"}
    assert r.unknown == [] and r.ambiguous == {}


def test_resolve_accepts_a_unique_partial_name():
    r = parser.resolve_bottles(["grouse"], ["Jim Beam White", "Famous Grouse"])
    assert r.matched == {"grouse": "Famous Grouse"}


def test_resolve_reports_ambiguous_partial_names():
    known = ["Jim Beam White", "Jim Beam Black"]
    r = parser.resolve_bottles(["jim beam"], known)
    assert r.matched == {}
    assert r.ambiguous == {"jim beam": ["Jim Beam White", "Jim Beam Black"]}


def test_resolve_lists_unknown_bottles_for_onboarding():
    r = parser.resolve_bottles(["Mystery Rye"], ["Famous Grouse"])
    assert r.unknown == ["Mystery Rye"]


def test_exact_match_wins_over_partial_matches():
    known = ["Jim Beam", "Jim Beam Black"]
    r = parser.resolve_bottles(["jim beam"], known)
    assert r.matched == {"jim beam": "Jim Beam"}


# --- goal-only arguments (e.g. /flight smoother) ---------------------------------


def test_parse_goal_defaults_to_balanced():
    assert parser.parse_goal("") == "balanced"
    assert parser.parse_goal("   ") == "balanced"


def test_parse_goal_accepts_presets_and_reference_bottles():
    assert parser.parse_goal("Smoother") == "smoother"
    assert parser.parse_goal('like "Glenfiddich 12"') == "like:Glenfiddich 12"


def test_parse_goal_rejects_everything_else():
    assert parser.parse_goal("tastier") is None
    assert parser.parse_goal("like") is None
    assert parser.parse_goal('smoother "extra"') is None


# --- typo tolerance (LLMs and thumbs both misspell bottle names) -----------------------

KNOWN = ["Old Forester", "Buffalo Trace", "Old Grand-Dad", "Ben Nevis 10"]


def test_a_single_close_misspelling_resolves_to_the_known_bottle():
    res = parser.resolve_bottles(["Old Forecaster", "buffalo trce"], KNOWN)
    assert res.matched == {"Old Forecaster": "Old Forester", "buffalo trce": "Buffalo Trace"}
    assert not res.unknown and not res.ambiguous


def test_a_name_that_is_not_close_to_anything_stays_unknown():
    res = parser.resolve_bottles(["Pappy Van Winkle"], KNOWN)
    assert res.unknown == ["Pappy Van Winkle"] and not res.matched


def test_a_misspelling_equally_close_to_two_bottles_is_ambiguous_not_guessed():
    known = ["Old Forester 86", "Old Forester 80"]
    res = parser.resolve_bottles(["Old Forrester 8"], known)
    assert not res.matched and not res.unknown
    assert set(res.ambiguous["Old Forrester 8"]) == set(known)


def test_exact_and_partial_matching_still_win_over_fuzzy():
    res = parser.resolve_bottles(["Ben Nevis"], KNOWN)
    assert res.matched == {"Ben Nevis": "Ben Nevis 10"}


def test_a_different_bottle_with_a_similar_style_name_is_never_fuzzy_matched():
    res = parser.resolve_bottles(["Old Forester"], ["Old Grand-Dad"])
    assert res.unknown == ["Old Forester"] and not res.matched and not res.ambiguous
