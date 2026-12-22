"""Blind three-glass flights: E (engine blend), B (best single bottle), S (split).

Arms are hidden behind random codes until the user has ranked the glasses.
"""

from __future__ import annotations

import json
import random
import sqlite3
import string
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from blendbot import store

NEAR_EQUAL_LIMIT = 10  # engine blend within this many points of equal -> S becomes a skewed split
SKEW_LEAD = 70


class FlightNotRanked(Exception):
    """Raised when the arm mapping is requested before the glasses have been ranked."""


def equal_split(names: Sequence[str]) -> dict[str, int]:
    n = len(names)
    base, extra = divmod(100, n)
    return {name: base + (1 if i < extra else 0) for i, name in enumerate(names)}


def skewed_split(names: Sequence[str]) -> dict[str, int]:
    """First bottle gets 70, the rest share 30 equally (n=2: 70/30, n=3: 70/15/15, n=4: 70/10/10/10)."""
    rest = (100 - SKEW_LEAD) // (len(names) - 1)
    return {name: SKEW_LEAD if i == 0 else rest for i, name in enumerate(names)}


def _split_arm(names: Sequence[str], engine_shares: Mapping[str, int]) -> dict[str, int]:
    equal = equal_split(names)
    if max(abs(engine_shares[n] - equal[n]) for n in names) < NEAR_EQUAL_LIMIT:
        return skewed_split(names)
    return equal


def _new_code(rng: random.Random, taken: set[str]) -> str:
    while True:
        code = "".join(rng.choices(string.ascii_uppercase, k=3))
        if code not in taken:
            return code


def build_flight(
    conn: sqlite3.Connection,
    record_id: int,
    *,
    proposal_index: int = 0,
    duplicate: bool = False,
    rng: random.Random | None = None,
    pour_ml: float = 25.0,
    blinding_quality: str = "self",
) -> int:
    rng = rng or random.Random()
    rec = store.get_blend_record(conn, record_id)
    if not rec["proposals"]:
        raise ValueError("this blend record has no proposal to test")
    proposal = rec["proposals"][proposal_index]
    names = proposal["bottles"]
    engine = dict(zip(names, proposal["shares"]))
    best = {rec["best_single_name"]: 100}

    arms: list[tuple[str, dict[str, int]]] = [("E", engine), ("B", best)]
    arms.append(("D", dict(best)) if duplicate else ("S", _split_arm(names, engine)))
    rng.shuffle(arms)

    cur = conn.execute(
        "INSERT INTO flights (ts, record_id, proposal_index, kind, blinding_quality, pour_ml) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            datetime.now(UTC).isoformat(),
            record_id,
            proposal_index,
            "duplicate" if duplicate else "standard",
            blinding_quality,
            pour_ml,
        ),
    )
    flight_id = cur.lastrowid
    taken: set[str] = set()
    for position, (arm, shares) in enumerate(arms, start=1):
        code = _new_code(rng, taken)
        taken.add(code)
        conn.execute(
            "INSERT INTO glasses (flight_id, arm, code, position, ratios_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (flight_id, arm, code, position, json.dumps(shares)),
        )
    conn.commit()
    return flight_id


def pour_instructions(conn: sqlite3.Connection, flight_id: int) -> list[dict]:
    """What the user sees while pouring: code, position and millilitres. Never the arm."""
    pour_ml = conn.execute(
        "SELECT pour_ml FROM flights WHERE id = ?", (flight_id,)
    ).fetchone()["pour_ml"]
    rows = conn.execute(
        "SELECT code, position, ratios_json FROM glasses WHERE flight_id = ? ORDER BY position",
        (flight_id,),
    ).fetchall()
    return [
        {
            "code": r["code"],
            "position": r["position"],
            "ml": {n: s / 100 * pour_ml for n, s in json.loads(r["ratios_json"]).items()},
        }
        for r in rows
    ]


def record_ranking(
    conn: sqlite3.Connection,
    flight_id: int,
    ranks: Mapping[str, int],
    *,
    stars: Mapping[str, int] | None = None,
    tags: Mapping[str, Sequence[str]] | None = None,
) -> None:
    flight = conn.execute("SELECT ranked FROM flights WHERE id = ?", (flight_id,)).fetchone()
    if flight is None:
        raise KeyError(f"no flight {flight_id}")
    if flight["ranked"]:
        raise ValueError("this flight has already been ranked")
    codes = {r["code"] for r in conn.execute(
        "SELECT code FROM glasses WHERE flight_id = ?", (flight_id,)
    )}
    if set(ranks) != codes:
        raise ValueError(f"ranking must cover exactly the glasses {sorted(codes)}")
    if sorted(ranks.values()) != list(range(1, len(codes) + 1)):
        raise ValueError("ranks must be a strict ordering 1..n with no ties")
    stars = stars or {}
    tags = tags or {}
    for code, rank in ranks.items():
        conn.execute(
            "UPDATE glasses SET rank = ?, stars = ?, tags_json = ? "
            "WHERE flight_id = ? AND code = ?",
            (rank, stars.get(code), json.dumps(list(tags.get(code, []))), flight_id, code),
        )
    conn.execute("UPDATE flights SET ranked = 1 WHERE id = ?", (flight_id,))
    conn.commit()


def reveal(conn: sqlite3.Connection, flight_id: int) -> list[dict]:
    flight = conn.execute("SELECT ranked FROM flights WHERE id = ?", (flight_id,)).fetchone()
    if flight is None:
        raise KeyError(f"no flight {flight_id}")
    if not flight["ranked"]:
        raise FlightNotRanked("rank the glasses before revealing which is which")
    rows = conn.execute(
        "SELECT code, arm, rank, ratios_json FROM glasses WHERE flight_id = ? ORDER BY rank",
        (flight_id,),
    ).fetchall()
    conn.execute("UPDATE flights SET revealed = 1 WHERE id = ?", (flight_id,))
    conn.commit()
    return [
        {
            "code": r["code"],
            "arm": r["arm"],
            "rank": r["rank"],
            "shares": json.loads(r["ratios_json"]),
        }
        for r in rows
    ]
