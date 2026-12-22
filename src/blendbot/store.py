"""SQLite persistence. Bottles, configs and blend records are append-only (enforced by triggers)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime

from blendbot.config import EngineConfig
from blendbot.engine import Bottle, Goal, RankResult, rank_blends

SOURCE_TIER = {"tasted": "measured", "wishart": "wishart", "llm_guess": "llm_guess"}
# Default standard deviation per value, by provenance (plan section 5).
SOURCE_SIGMA = {"tasted": 1.0, "wishart": 1.0, "llm_guess": 1.5}

_APPEND_ONLY = ("bottles", "configs", "blend_records")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bottles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    profile_json TEXT NOT NULL,
    source TEXT NOT NULL,
    sigma REAL NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (name, version)
);
CREATE TABLE IF NOT EXISTS configs (
    hash TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blend_records (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    config_hash TEXT NOT NULL REFERENCES configs (hash),
    bottles_json TEXT NOT NULL,
    goal_json TEXT NOT NULL,
    proposals_json TEXT NOT NULL,
    best_single_name TEXT,
    best_single_score REAL
);
CREATE TABLE IF NOT EXISTS ratings (
    id INTEGER PRIMARY KEY,
    record_id INTEGER NOT NULL REFERENCES blend_records (id),
    ts TEXT NOT NULL,
    stars INTEGER,
    tags_json TEXT NOT NULL,
    dimension TEXT,
    direction TEXT,
    palate_state TEXT,
    explanation_mode TEXT,
    prose_match INTEGER,
    excluded_from_eval INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS flights (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    record_id INTEGER NOT NULL REFERENCES blend_records (id),
    proposal_index INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('standard', 'duplicate')),
    blinding_quality TEXT NOT NULL,
    pour_ml REAL NOT NULL,
    ranked INTEGER NOT NULL DEFAULT 0,
    revealed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS glasses (
    id INTEGER PRIMARY KEY,
    flight_id INTEGER NOT NULL REFERENCES flights (id),
    arm TEXT NOT NULL CHECK (arm IN ('E', 'B', 'S', 'D')),
    code TEXT NOT NULL,
    position INTEGER NOT NULL,
    ratios_json TEXT NOT NULL,
    rank INTEGER,
    stars INTEGER,
    tags_json TEXT NOT NULL DEFAULT '[]',
    excluded_from_eval INTEGER NOT NULL DEFAULT 0,
    UNIQUE (flight_id, code),
    UNIQUE (flight_id, position)
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} "
                f"BEFORE {op} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )
    conn.commit()
    return conn


# --- bottles ------------------------------------------------------------------


def add_bottle(
    conn: sqlite3.Connection, name: str, profile: dict, source: str
) -> int:
    if source not in SOURCE_TIER:
        raise ValueError(f"unknown source {source!r}; expected one of {sorted(SOURCE_TIER)}")
    row = conn.execute("SELECT MAX(version) FROM bottles WHERE name = ?", (name,)).fetchone()
    version = (row[0] or 0) + 1
    cur = conn.execute(
        "INSERT INTO bottles (name, version, profile_json, source, sigma, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, version, json.dumps(profile), source, SOURCE_SIGMA[source], _now()),
    )
    conn.commit()
    return cur.lastrowid


def latest_bottle(conn: sqlite3.Connection, name: str) -> Bottle | None:
    row = conn.execute(
        "SELECT profile_json, source FROM bottles WHERE name = ? ORDER BY version DESC LIMIT 1",
        (name,),
    ).fetchone()
    if row is None:
        return None
    return Bottle(name, json.loads(row["profile_json"]), SOURCE_TIER[row["source"]])


def latest_bottles(conn: sqlite3.Connection) -> list[Bottle]:
    """The current version of every bottle, ordered by name."""
    rows = conn.execute(
        "SELECT b.name, b.profile_json, b.source FROM bottles b "
        "JOIN (SELECT name, MAX(version) AS v FROM bottles GROUP BY name) m "
        "ON b.name = m.name AND b.version = m.v ORDER BY b.name"
    ).fetchall()
    return [
        Bottle(r["name"], json.loads(r["profile_json"]), SOURCE_TIER[r["source"]]) for r in rows
    ]


def bottle_versions(conn: sqlite3.Connection, name: str) -> list[dict]:
    rows = conn.execute(
        "SELECT version, profile_json, source, sigma, created_at FROM bottles "
        "WHERE name = ? ORDER BY version",
        (name,),
    ).fetchall()
    return [
        {
            "version": r["version"],
            "profile": json.loads(r["profile_json"]),
            "source": r["source"],
            "sigma": r["sigma"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


# --- blend records ------------------------------------------------------------


def _goal_to_dict(goal: Goal, name: str | None = None) -> dict:
    data = {"target": dict(goal.target), "weights": dict(goal.weights)}
    if name is not None:
        data["name"] = name
    return data


def _goal_from_dict(data: dict) -> Goal:
    return Goal(target=data["target"], weights=data["weights"])


def create_blend_record(
    conn: sqlite3.Connection,
    bottles: Sequence[Bottle],
    goal: Goal,
    cfg: EngineConfig,
    result: RankResult,
    goal_name: str | None = None,
) -> int:
    """Snapshot everything the engine used, by value, before a proposal is shown."""
    conn.execute(
        "INSERT OR IGNORE INTO configs (hash, config_json, created_at) VALUES (?, ?, ?)",
        (cfg.hash(), cfg.to_json(), _now()),
    )
    bottles_json = json.dumps(
        [{"name": b.name, "profile": dict(b.profile), "tier": b.tier} for b in bottles]
    )
    proposals_json = json.dumps(
        [
            {
                "bottles": list(p.bottles),
                "shares": list(p.shares),
                "score": p.score,
                "predicted": dict(p.predicted),
            }
            for p in result.proposals
        ]
    )
    cur = conn.execute(
        "INSERT INTO blend_records (ts, config_hash, bottles_json, goal_json, proposals_json, "
        "best_single_name, best_single_score) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            _now(),
            cfg.hash(),
            bottles_json,
            json.dumps(_goal_to_dict(goal, goal_name)),
            proposals_json,
            result.best_single_name,
            result.best_single_score,
        ),
    )
    conn.commit()
    return cur.lastrowid


def get_blend_record(conn: sqlite3.Connection, record_id: int) -> dict:
    row = conn.execute("SELECT * FROM blend_records WHERE id = ?", (record_id,)).fetchone()
    if row is None:
        raise KeyError(f"no blend record {record_id}")
    return {
        "id": row["id"],
        "ts": row["ts"],
        "config_hash": row["config_hash"],
        "bottles": json.loads(row["bottles_json"]),
        "goal": json.loads(row["goal_json"]),
        "proposals": json.loads(row["proposals_json"]),
        "best_single_name": row["best_single_name"],
        "best_single_score": row["best_single_score"],
    }


def replay(conn: sqlite3.Connection, record_id: int) -> RankResult:
    """Re-run the engine from the stored snapshot (not from current bottles or config)."""
    rec = get_blend_record(conn, record_id)
    cfg_row = conn.execute(
        "SELECT config_json FROM configs WHERE hash = ?", (rec["config_hash"],)
    ).fetchone()
    cfg = EngineConfig.from_json(cfg_row["config_json"])
    bottles = [Bottle(b["name"], b["profile"], b["tier"]) for b in rec["bottles"]]
    return rank_blends(bottles, _goal_from_dict(rec["goal"]), cfg)


# --- ratings ------------------------------------------------------------------


def add_rating(
    conn: sqlite3.Connection,
    record_id: int,
    *,
    stars: int | None = None,
    tags: Sequence[str] = (),
    dimension: str | None = None,
    direction: str | None = None,
    palate_state: str | None = None,
    explanation_mode: str | None = None,
    prose_match: bool | None = None,
    excluded_from_eval: bool = False,
) -> int:
    cur = conn.execute(
        "INSERT INTO ratings (record_id, ts, stars, tags_json, dimension, direction, "
        "palate_state, explanation_mode, prose_match, excluded_from_eval) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record_id,
            _now(),
            stars,
            json.dumps(list(tags)),
            dimension,
            direction,
            palate_state,
            explanation_mode,
            None if prose_match is None else int(prose_match),
            int(excluded_from_eval),
        ),
    )
    conn.commit()
    return cur.lastrowid
