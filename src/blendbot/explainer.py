"""Explanations that only restate engine facts.

The engine produces a facts object. The LLM may paraphrase it, but a post-check rejects any
flavor term or number that is not in the facts, and the fixed template takes over.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from blendbot import llm
from blendbot.engine import PRESETS, Bottle, Goal, Proposal, RankResult

MAX_LEN = 600

DIM_ALIASES: dict[str, set[str]] = {
    "sweet_vanilla": {"sweet", "sweetness", "vanilla"},
    "smoke": {"smoke", "smoky", "peat", "peaty"},
    "oak": {"oak", "oaky", "wood", "woody", "char", "charred"},
    "fruit": {"fruit", "fruity", "apple", "pear", "citrus"},
    "heat": {"heat", "hot", "burn", "harsh", "warmth"},
    "body": {"body", "thin", "full", "weight"},
}
GOAL_WORDS = set(PRESETS)
# Flavor words that are never allowed unless a fact supports them.
EXTRA_FLAVORS = {
    "honey", "toffee", "caramel", "butterscotch", "chocolate", "spice", "spicy", "pepper",
    "nutty", "malty", "floral", "tobacco", "leather", "tropical", "coffee", "cinnamon",
}
ALL_TERMS: set[str] = set().union(*DIM_ALIASES.values()) | GOAL_WORDS | EXTRA_FLAVORS

DIM_LABELS = {
    "sweet_vanilla": "sweetness and vanilla",
    "smoke": "smoke",
    "oak": "oak",
    "fruit": "fruit",
    "heat": "heat",
    "body": "body",
}


def facts_for(
    proposal: Proposal,
    result: RankResult,
    goal: Goal,
    goal_name: str,
    bottles: Sequence[Bottle],
) -> dict[str, Any]:
    by_name = {b.name: b for b in bottles}
    single = by_name[result.best_single_name]
    improved = [
        d
        for d, target in goal.target.items()
        if proposal.predicted[d] is not None
        and single.profile.get(d) is not None
        and abs(proposal.predicted[d] - target) < abs(single.profile[d] - target) - 1e-9
    ]
    in_play = set(goal.target) | set(improved)
    vocabulary: set[str] = {w for d in in_play for w in DIM_ALIASES.get(d, set())}
    if goal_name in GOAL_WORDS:
        vocabulary.add(goal_name)

    used = [by_name[n] for n in proposal.bottles]
    wishart = sum(1 for b in used if b.tier == "wishart")
    if wishart:
        note = (
            f"{wishart} of {len(used)} bottles use Wishart distillery data, not your own "
            "tasting; treat this as a starting point."
        )
    else:
        note = "All bottles have been tasted and scored by you."
    return {
        "shares": dict(zip(proposal.bottles, proposal.shares)),
        "best_single": result.best_single_name,
        "goal": goal_name,
        "improved_dims": improved,
        "confidence_note": note,
        "vocabulary": vocabulary,
    }


def template_explanation(facts: dict[str, Any]) -> str:
    blend = " + ".join(f"{share}% {name}" for name, share in facts["shares"].items())
    best = facts["best_single"]
    goal = facts["goal"]
    if facts["improved_dims"]:
        dims = ", ".join(DIM_LABELS[d] for d in facts["improved_dims"])
        move = f"Compared with {best} poured straight, it moves closer to the '{goal}' target on {dims}."
    else:
        move = f"It scores above {best} poured straight on the '{goal}' target overall."
    return f"Suggested blend: {blend}. {move} {facts['confidence_note']}"


def tasting_recipe(pour_ml: float) -> str:
    return (
        f"Pour {pour_ml:g} ml per glass at the positions shown, label the glasses with tape, "
        "shuffle them, then nose and taste each. Rest 10 minutes, rinse with water between "
        "glasses, and rank them from best to worst."
    )


def _prompt(facts: dict[str, Any]) -> str:
    visible = {k: v for k, v in facts.items() if k != "vocabulary"}
    return (
        "Rewrite these blend facts as two or three plain sentences for a home whiskey blender. "
        "Use ONLY the facts below. Do not add flavors, numbers, ratios or claims that are not in "
        "the facts.\nFacts:\n" + json.dumps(visible)
    )


def _passes_check(text: str, facts: dict[str, Any]) -> bool:
    text = text.strip()
    if not text or len(text) > MAX_LEN:
        return False
    # Bottle names may contain flavor words or numbers; they are not claims.
    scrubbed = text
    for name in sorted(facts["shares"], key=len, reverse=True):
        scrubbed = re.sub(re.escape(name), " ", scrubbed, flags=re.IGNORECASE)
    allowed_numbers = {str(s) for s in facts["shares"].values()}
    if any(n not in allowed_numbers for n in re.findall(r"\d+(?:\.\d+)?", scrubbed)):
        return False
    words = set(re.findall(r"[a-z]+", scrubbed.lower()))
    return not any(w in ALL_TERMS and w not in facts["vocabulary"] for w in words)


def explain(facts: dict[str, Any], provider: llm.Provider | None) -> tuple[str, str]:
    """Return (text, mode) where mode is 'llm' or 'template'."""
    fallback = (template_explanation(facts), "template")
    if provider is None:
        return fallback
    try:
        text = provider(_prompt(facts))
    except Exception:
        return fallback
    if isinstance(text, str) and _passes_check(text, facts):
        return text.strip(), "llm"
    return fallback
