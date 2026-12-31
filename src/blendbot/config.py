"""Engine configuration. Every blend record stores a hash of this, so changes are traceable."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass


@dataclass(frozen=True)
class EngineConfig:
    step: int = 5  # ratio grid step, in percentage points
    min_share: int = 10  # smallest allowed component share
    max_share: int = 80  # hard cap on any one component (raised from 60 on 2026-12-31)
    margin: float = 0.1  # provisional: blend must beat best single bottle by this much
    top_n: int = 3  # proposals returned
    min_bottles: int = 2
    max_bottles: int = 4
    dedupe_distance: int = 10  # same-bottle proposals closer than this on every share are duplicates

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> EngineConfig:
        return cls(**json.loads(text))

    def hash(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()
