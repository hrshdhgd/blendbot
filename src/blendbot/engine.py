"""Engine v0: a pure function from bottle profiles and a goal to ranked blend proposals.

No network, database, or LLM access. Unknown dimensions (None) are never treated as zero: a
blend with an unknown goal dimension simply cannot be scored.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations

from blendbot.config import EngineConfig

DIMS: tuple[str, ...] = ("sweet_vanilla", "smoke", "oak", "fruit", "heat", "body")

# Tiers whose profiles the engine will rank. `llm_guess` must be confirmed (-> measured) first.
ELIGIBLE_TIERS = frozenset({"measured", "wishart"})


@dataclass(frozen=True)
class Bottle:
    name: str
    profile: Mapping[str, float | None]
    tier: str = "measured"


@dataclass(frozen=True)
class Goal:
    target: Mapping[str, float]
    weights: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Proposal:
    bottles: tuple[str, ...]
    shares: tuple[int, ...]
    score: float
    predicted: Mapping[str, float | None]


@dataclass(frozen=True)
class RankResult:
    proposals: list[Proposal]
    best_single_name: str | None
    best_single_score: float | None
    eligible_names: tuple[str, ...]


PRESETS: dict[str, Goal] = {
    "smoother": Goal(
        {"heat": 0.0, "body": 3.0, "sweet_vanilla": 3.0}, {"heat": 2.0}
    ),
    "smokier": Goal({"smoke": 4.0, "heat": 1.0}, {"smoke": 2.0}),
    "fruitier": Goal({"fruit": 4.0, "heat": 1.0}, {"fruit": 2.0}),
    "sweeter": Goal({"sweet_vanilla": 4.0, "heat": 1.0}, {"sweet_vanilla": 2.0}),
    "balanced": Goal({d: 2.0 for d in DIMS if d != "heat"} | {"heat": 0.0}),
}


def goal_from_bottle(reference: Bottle) -> Goal:
    """'Taste like X': the reference bottle's known dimensions become the target."""
    return Goal({d: v for d, v in reference.profile.items() if v is not None})


@lru_cache(maxsize=None)
def _grid(n: int, step: int, lo: int, hi: int) -> tuple[tuple[int, ...], ...]:
    def gen(k: int, total: int):
        if k == 1:
            if lo <= total <= hi and total % step == 0:
                yield (total,)
            return
        upper = min(hi, total - lo * (k - 1))
        for s in range(lo, upper + 1, step):
            for rest in gen(k - 1, total - s):
                yield (s, *rest)

    return tuple(gen(n, 100))


def ratio_grid(n: int, cfg: EngineConfig) -> tuple[tuple[int, ...], ...]:
    """All ordered share tuples for n components: sum 100, floor/cap applied, on the step grid."""
    return _grid(n, cfg.step, cfg.min_share, cfg.max_share)


def mix(bottles: Sequence[Bottle], shares: Sequence[int]) -> dict[str, float | None]:
    """Weighted average per dimension; a dimension unknown in any component stays unknown."""
    total = sum(shares)
    out: dict[str, float | None] = {}
    for d in DIMS:
        values = [b.profile.get(d) for b in bottles]
        if any(v is None for v in values):
            out[d] = None
        else:
            out[d] = sum(v * s for v, s in zip(values, shares)) / total
    return out


def _weights(goal: Goal) -> dict[str, float]:
    return {d: goal.weights.get(d, 1.0) for d in goal.target}


def score(profile: Mapping[str, float | None], goal: Goal) -> float | None:
    """Negative weighted mean absolute distance to the goal; None if a goal dimension is unknown."""
    if not goal.target:
        raise ValueError("goal has no target dimensions")
    weights = _weights(goal)
    distance = 0.0
    for d, target in goal.target.items():
        value = profile.get(d)
        if value is None:
            return None
        distance += weights[d] * abs(value - target)
    return -distance / sum(weights.values())


def _too_close(a: Proposal, b: Proposal, limit: int) -> bool:
    if sorted(a.bottles) != sorted(b.bottles):
        return False
    other = dict(zip(b.bottles, b.shares))
    return all(abs(s - other[n]) < limit for n, s in zip(a.bottles, a.shares))


def rank_blends(
    bottles: Sequence[Bottle], goal: Goal, cfg: EngineConfig
) -> RankResult:
    eligible = [b for b in bottles if b.tier in ELIGIBLE_TIERS]
    eligible_names = tuple(b.name for b in eligible)

    singles = [(score(b.profile, goal), b.name) for b in eligible]
    singles = [(s, n) for s, n in singles if s is not None]
    best_single_score, best_single_name = (
        max(singles, key=lambda x: (x[0], x[1])) if singles else (None, None)
    )

    if len(eligible) < cfg.min_bottles or best_single_score is None:
        return RankResult([], best_single_name, best_single_score, eligible_names)

    dims = list(goal.target)
    weights = _weights(goal)
    weight_sum = sum(weights.values())
    # Only bottles with every goal dimension known can take part in a blend.
    vectors = {
        b.name: [b.profile[d] for d in dims]
        for b in eligible
        if all(b.profile.get(d) is not None for d in dims)
    }
    by_name = {b.name: b for b in eligible}
    targets = [goal.target[d] for d in dims]
    wlist = [weights[d] for d in dims]

    threshold = best_single_score + cfg.margin
    scored: list[tuple[float, tuple[str, ...], tuple[int, ...]]] = []
    names = sorted(vectors)
    for n in range(cfg.min_bottles, min(cfg.max_bottles, len(names)) + 1):
        grid = ratio_grid(n, cfg)
        for combo in combinations(names, n):
            vecs = [vectors[c] for c in combo]
            for shares in grid:
                dist = 0.0
                for j in range(len(dims)):
                    blended = sum(v[j] * s for v, s in zip(vecs, shares)) / 100
                    dist += wlist[j] * abs(blended - targets[j])
                s = -dist / weight_sum
                if s > threshold:
                    scored.append((s, combo, shares))

    scored.sort(key=lambda x: (-x[0], x[1], x[2]))

    proposals: list[Proposal] = []
    for s, combo, shares in scored:
        candidate = Proposal(
            bottles=combo,
            shares=shares,
            score=s,
            predicted=mix([by_name[c] for c in combo], shares),
        )
        if any(_too_close(candidate, p, cfg.dedupe_distance) for p in proposals):
            continue
        proposals.append(candidate)
        if len(proposals) == cfg.top_n:
            break

    return RankResult(proposals, best_single_name, best_single_score, eligible_names)
