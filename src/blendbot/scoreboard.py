"""Gate 1 and noise-gate math, plus results.tsv logging. Thresholds mirror KILL.md."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

GATE_FLIGHTS = 12  # Gate 1 judges exactly the first 12 complete flights (no optional stopping)
GATE_E_FIRST = 7
GATE_E_BEATS_S = 8
NOISE_MIN_DUPLICATES = 3

RESULT_STATUSES = {"keep", "discard", "crash"}
RESULTS_HEADER = "commit\tmetric_value\tstatus\tdescription\n"


@dataclass(frozen=True)
class Gate1Result:
    n: int  # complete flights counted toward the gate (at most GATE_FLIGHTS)
    e_first: int
    e_beats_s: int
    status: str  # "pending" | "pass" | "fail"
    recommendation: str | None  # on fail: "bottle_recommender" | "freeze_logbook"


@dataclass(frozen=True)
class NoiseResult:
    n_duplicates: int
    n_far: int
    noisy: bool


def _complete_flights(conn: sqlite3.Connection) -> list[dict[str, int]]:
    """Ranked standard flights with no excluded glass, as {arm: rank}, oldest first."""
    flights = conn.execute(
        "SELECT id FROM flights WHERE kind = 'standard' AND ranked = 1 ORDER BY id"
    ).fetchall()
    out = []
    for f in flights:
        rows = conn.execute(
            "SELECT arm, rank, excluded_from_eval FROM glasses WHERE flight_id = ?", (f["id"],)
        ).fetchall()
        if any(r["excluded_from_eval"] for r in rows):
            continue
        out.append({r["arm"]: r["rank"] for r in rows})
    return out


def gate1(conn: sqlite3.Connection) -> Gate1Result:
    flights = _complete_flights(conn)[:GATE_FLIGHTS]
    n = len(flights)
    e_first = sum(1 for f in flights if f["E"] == 1)
    e_beats_s = sum(1 for f in flights if f["E"] < f["S"])
    if n < GATE_FLIGHTS:
        return Gate1Result(n, e_first, e_beats_s, "pending", None)
    if e_first >= GATE_E_FIRST and e_beats_s >= GATE_E_BEATS_S:
        return Gate1Result(n, e_first, e_beats_s, "pass", None)
    # Failed. If E still beats the split often but is rarely first, it is not beating the best
    # single bottle: keep only a single-bottle recommender. Otherwise freeze as a logbook.
    recommendation = "bottle_recommender" if e_beats_s >= GATE_E_BEATS_S else "freeze_logbook"
    return Gate1Result(n, e_first, e_beats_s, "fail", recommendation)


def running_win_rate(conn: sqlite3.Connection) -> float | None:
    """Share of all complete flights (not just the first 12) where E ranked first."""
    flights = _complete_flights(conn)
    if not flights:
        return None
    return sum(1 for f in flights if f["E"] == 1) / len(flights)


def noise_gate(conn: sqlite3.Connection) -> NoiseResult:
    """Duplicate flights: identical B and D glasses ranked two places apart count as 'far'."""
    flights = conn.execute(
        "SELECT id FROM flights WHERE kind = 'duplicate' AND ranked = 1 ORDER BY id"
    ).fetchall()
    n_duplicates = n_far = 0
    for f in flights:
        rows = conn.execute(
            "SELECT arm, rank, excluded_from_eval FROM glasses WHERE flight_id = ?", (f["id"],)
        ).fetchall()
        if any(r["excluded_from_eval"] for r in rows):
            continue
        ranks = {r["arm"]: r["rank"] for r in rows}
        n_duplicates += 1
        if abs(ranks["B"] - ranks["D"]) == 2:
            n_far += 1
    noisy = n_duplicates >= NOISE_MIN_DUPLICATES and n_far / n_duplicates > 0.5
    return NoiseResult(n_duplicates, n_far, noisy)


def append_results_row(
    path: str | Path, commit: str, metric_value: float, status: str, description: str
) -> None:
    if status not in RESULT_STATUSES:
        raise ValueError(f"status must be one of {sorted(RESULT_STATUSES)}")
    fields = (commit, str(metric_value), description)
    if any(c in f for f in fields for c in "\t\n"):
        raise ValueError("results fields may not contain tabs or newlines")
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        path.write_text(RESULTS_HEADER)
    with path.open("a") as fh:
        fh.write(f"{commit}\t{metric_value}\t{status}\t{description}\n")
