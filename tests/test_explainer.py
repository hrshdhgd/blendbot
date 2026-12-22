import pytest

from blendbot import explainer
from blendbot.config import EngineConfig
from blendbot.engine import DIMS, Bottle, Goal, rank_blends

CFG = EngineConfig()
GOAL = Goal(target={"heat": 1.6, "body": 1.8, "sweet_vanilla": 1.8})


def profile(**dims):
    p = {d: 2.0 for d in DIMS}
    p.update(dims)
    return p


def setup(tier_hot="measured", tier_thin="measured"):
    bottles = [
        Bottle("Hot", profile(heat=4.0, body=3.0, sweet_vanilla=3.0), tier_hot),
        Bottle("Thin", profile(heat=0.0, body=1.0, sweet_vanilla=1.0), tier_thin),
    ]
    result = rank_blends(bottles, GOAL, CFG)
    assert result.proposals
    return bottles, result


def make_facts(**kwargs):
    bottles, result = setup(**kwargs)
    return explainer.facts_for(result.proposals[0], result, GOAL, "smoother", bottles)


def returns(text):
    return lambda prompt: text


# --- facts ----------------------------------------------------------------------


def test_facts_carry_ratios_best_single_and_goal():
    facts = make_facts()
    assert facts["shares"] == {"Hot": 40, "Thin": 60}
    assert facts["best_single"] == "Thin"
    assert facts["goal"] == "smoother"


def test_facts_name_the_dimensions_where_the_blend_moves_closer_to_the_goal():
    facts = make_facts()
    # Thin alone has heat 0.0 (target 1.6); the blend sits at 1.6.
    assert "heat" in facts["improved_dims"]


def test_facts_vocabulary_only_contains_terms_for_dimensions_in_play():
    facts = make_facts()
    vocab = facts["vocabulary"]
    assert {"heat", "hot", "body"} <= vocab
    assert "smoke" not in vocab and "oak" not in vocab and "fruit" not in vocab


def test_confidence_note_is_plain_about_wishart_bottles():
    facts = make_facts(tier_hot="wishart")
    assert "Wishart" in facts["confidence_note"]
    assert "1 of 2" in facts["confidence_note"]


def test_confidence_note_for_fully_tasted_bottles():
    assert "tasted" in make_facts()["confidence_note"].lower()


# --- template ---------------------------------------------------------------------


def test_template_mentions_ratios_names_and_the_confidence_note():
    facts = make_facts()
    text = explainer.template_explanation(facts)
    assert "40%" in text and "60%" in text
    assert "Hot" in text and "Thin" in text
    assert facts["confidence_note"] in text


def test_template_is_deterministic():
    facts = make_facts()
    assert explainer.template_explanation(facts) == explainer.template_explanation(facts)


# --- LLM explanation with post-check -------------------------------------------------


def test_clean_llm_paraphrase_is_accepted():
    facts = make_facts()
    good = "A 40% Hot and 60% Thin blend lands closer to the smoother target on heat and body."
    text, mode = explainer.explain(facts, returns(good))
    assert (text, mode) == (good, "llm")


@pytest.mark.parametrize(
    "bad",
    [
        "40% Hot and 60% Thin, with notes of honey and toffee.",  # flavor not in facts
        "A 70/30 mix of Hot and Thin is smoother.",  # ratio not in facts
        "40% Hot and 60% Thin gives a peaty, smoky finish.",  # smoke not in play
        "x" * 700,  # too long
        "",  # empty
    ],
)
def test_llm_text_that_fails_the_post_check_falls_back_to_the_template(bad):
    facts = make_facts()
    text, mode = explainer.explain(facts, returns(bad))
    assert mode == "template"
    assert text == explainer.template_explanation(facts)


def test_llm_failure_falls_back_to_the_template():
    def fails(prompt):
        raise TimeoutError()

    facts = make_facts()
    assert explainer.explain(facts, fails) == (explainer.template_explanation(facts), "template")


def test_missing_provider_uses_the_template():
    facts = make_facts()
    assert explainer.explain(facts, None)[1] == "template"


def test_llm_prompt_contains_the_facts_and_forbids_new_claims():
    seen = []

    def provider(prompt):
        seen.append(prompt)
        return "A 40% Hot and 60% Thin blend suits the smoother goal."

    explainer.explain(make_facts(), provider)
    assert '"Hot": 40' in seen[0]
    assert "only" in seen[0].lower()


# --- tasting recipe ---------------------------------------------------------------------


def test_tasting_recipe_is_a_fixed_template_that_mentions_blind_ranking():
    a = explainer.tasting_recipe(25)
    b = explainer.tasting_recipe(25)
    assert a == b
    assert "25 ml" in a and "rank" in a.lower() and "10 minutes" in a
