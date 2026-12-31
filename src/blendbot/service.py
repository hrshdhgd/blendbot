"""Bot logic with no Telegram types: commands, free text and button callbacks in, replies out.

Only the allowlisted user gets any reply at all. Everything is plain data so it can be tested
without a network; `telegram_bot.py` is a thin adapter around this class.
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass, field

from blendbot import explainer, flight, parser, scoreboard, store
from blendbot import profile as prof
from blendbot.config import EngineConfig
from blendbot.engine import (
    DIMS,
    ELIGIBLE_TIERS,
    PRESETS,
    Bottle,
    Goal,
    RankResult,
    goal_from_bottle,
    rank_blends,
)
from blendbot.llm import Provider

ORDINALS = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}
ARM_LABELS = {
    "E": "Engine blend",
    "B": "Best single bottle",
    "S": "Split",
    "D": "Duplicate of the best single bottle",
}
TIER_LABELS = {
    "measured": "tasted by you",
    "wishart": "Wishart distillery data",
    "llm_guess": "unconfirmed guess (confirm with /profile)",
}
HELP = (
    "blendbot: blind blend flights for your whiskeys.\n\n"
    "/profile <bottle> — score a bottle by tasting it\n"
    "/bottles — list your bottles\n"
    "/flight [goal] — run a blind three-glass flight\n"
    "/blend — a quick suggestion (unblinded)\n"
    "/scoreboard — Gate 1 progress\n"
    "/history — recent flights\n\n"
    f"Goals: {', '.join(PRESETS)}, or: like \"Some Bottle\""
)
BLEND_HINT = (
    "I couldn't read that. Use:\n"
    '/blend "Bottle A" "Bottle B" smoother\n'
    '/blend "Bottle A" "Bottle B" like "Reference Bottle"\n'
    f"Goals: {', '.join(PRESETS)}"
)


@dataclass(frozen=True)
class Button:
    label: str
    data: str


@dataclass
class Reply:
    text: str
    buttons: list[list[Button]] = field(default_factory=list)


def _one(text: str) -> list[Reply]:
    return [Reply(text)]


def _shares_text(shares: dict[str, int]) -> str:
    return " + ".join(f"{s}% {n}" for n, s in shares.items())


GUESS_NOTE = (
    "These suggestions are an AI's rough guess about this bottle, not measurements. "
    "Tap Use if it matches how the whiskey tastes to you, or pick your own score. "
    "Nothing counts until you finish all six."
)


class BlendService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        allowed_user_id: int,
        json_llm: Provider | None = None,
        text_llm: Provider | None = None,
        cfg: EngineConfig | None = None,
        rng: random.Random | None = None,
        duplicate_rate: float = 0.2,
        pour_ml: float = 25.0,
    ):
        self.conn = conn
        self.allowed_user_id = allowed_user_id
        self.json_llm = json_llm
        self.text_llm = text_llm
        self.cfg = cfg or EngineConfig()
        self.rng = rng or random.Random()
        self.duplicate_rate = duplicate_rate
        self.pour_ml = pour_ml
        self._profile: prof.ProfileSession | None = None
        self._ranking: dict | None = None  # {"flight_id": int, "order": [codes]}
        self._modes: dict[int, str] = {}  # blend record id -> explanation mode

    # --- entry points -----------------------------------------------------------

    def command(self, user_id: int, name: str, args: str) -> list[Reply]:
        if user_id != self.allowed_user_id:
            return []
        handlers = {
            "start": lambda a: _one(HELP),
            "help": lambda a: _one(HELP),
            "bottles": lambda a: self._bottles(),
            "profile": self._profile_start,
            "blend": self._blend,
            "flight": self._flight,
            "scoreboard": lambda a: self._scoreboard(),
            "history": lambda a: self._history(),
        }
        handler = handlers.get(name)
        return handler(args) if handler else _one("Unknown command. Try /help.")

    def text(self, user_id: int, text: str) -> list[Reply]:
        if user_id != self.allowed_user_id:
            return []
        return self._blend(text)

    def callback(self, user_id: int, data: str) -> list[Reply]:
        if user_id != self.allowed_user_id:
            return []
        prefix, _, rest = data.partition(":")
        handlers = {
            "p": self._profile_answer,
            "r": self._rank_tap,
            "s": self._star,
            "m": self._prose_match,
            "d": self._dimension,
            "t": self._direction,
        }
        handler = handlers.get(prefix)
        if handler is None:
            return _one("That button has expired.")
        try:
            return handler(rest)
        except (ValueError, KeyError):
            return _one("That button has expired.")

    # --- shared helpers ---------------------------------------------------------

    def _known(self) -> dict[str, Bottle]:
        return {b.name: b for b in store.latest_bottles(self.conn)}

    def _resolve_goal(
        self, goal_name: str, known: dict[str, Bottle]
    ) -> tuple[Goal | None, str | None, list[Reply] | None]:
        """Return (goal, bottle to exclude from candidates, error replies)."""
        if goal_name in PRESETS:
            return PRESETS[goal_name], None, None
        ref = goal_name.removeprefix("like:")
        res = parser.resolve_bottles([ref], list(known))
        if res.ambiguous:
            options = ", ".join(res.ambiguous[ref])
            return None, None, _one(f"'{ref}' could be: {options}. Be more specific.")
        if res.unknown:
            return None, None, _one(f"I don't know a reference bottle called '{ref}'. Add it with /profile {ref}.")
        reference = known[res.matched[ref]]
        if reference.tier == "llm_guess":
            return None, None, _one(
                f"{reference.name} is only an unconfirmed guess. Confirm it with /profile first."
            )
        return goal_from_bottle(reference), reference.name, None

    def _no_blend_reply(self, result: RankResult, goal_name: str) -> list[Reply]:
        if result.best_single_name is None:
            return _one("I need at least two scored bottles for that. Score them with /profile <name>.")
        return _one(
            f"No blend beats {result.best_single_name} poured straight for '{goal_name}' "
            f"(margin {self.cfg.margin}). Just drink {result.best_single_name}, or try another goal."
        )

    # --- /profile ---------------------------------------------------------------

    def _profile_start(self, args: str) -> list[Reply]:
        name = args.strip().strip('"').strip()
        if not name:
            return _one("Usage: /profile <bottle name>")
        existing = store.latest_bottle(self.conn, name)
        prefill = None
        if existing is not None and existing.tier == "llm_guess":
            prefill = {
                d: None if v is None else int(round(v)) for d, v in existing.profile.items()
            }
        elif existing is None:
            prefill = prof.guess_profile(self.json_llm, name)
            if prefill:
                # Kept, but at a tier the engine never ranks until you confirm it.
                prof.save_unconfirmed_guess(self.conn, name, prefill)
        self._profile = prof.ProfileSession(name, prefill)
        replies = [self._profile_question()]
        if prefill:
            replies.insert(0, Reply(GUESS_NOTE))
        return replies

    def _profile_question(self) -> Reply:
        session = self._profile
        q = session.current()
        dim = q["dimension"]
        lines = [f"{session.bottle_name} — {session.index + 1}/{len(DIMS)}: {explainer.DIM_LABELS[dim]}"]
        lines += [f"{score} = {text}" for score, text in q["anchors"].items()]
        if q["suggested"] is not None:
            lines.append(f"(Suggested guess: {q['suggested']})")
        score_row = [Button(str(s), f"p:{s}") for s in range(5)]
        extra = [Button("Can't tell", "p:x")]
        if session.index > 0:
            extra.append(Button("Back", "p:b"))
        if q["suggested"] is not None:
            extra.append(Button(f"Use {q['suggested']}", "p:s"))
        return Reply("\n".join(lines), [score_row, extra])

    def _profile_answer(self, value: str) -> list[Reply]:
        session = self._profile
        if session is None:
            return _one("No profile in progress. Start one with /profile <bottle name>.")
        if value == "b":
            session.back()
            return [self._profile_question()]
        if value == "s":
            try:
                session.confirm_suggestion()
            except ValueError:
                return _one("There's no suggestion for this question.")
        elif value == "x":
            session.answer(None)
        else:
            session.answer(int(value))
        if not session.done:
            return [self._profile_question()]
        prof.save(self.conn, session)
        low = prof.low_confidence_dims(self.conn, session.bottle_name)
        text = f"Saved {session.bottle_name} as tasted by you."
        if low:
            text += f" Marked 'can't tell': {', '.join(low)}."
        self._profile = None
        return _one(text)

    # --- /bottles ---------------------------------------------------------------

    def _bottles(self) -> list[Reply]:
        bottles = store.latest_bottles(self.conn)
        if not bottles:
            return _one("No bottles yet. Add one with /profile <name>.")
        lines = []
        for b in bottles:
            line = f"{b.name} — {TIER_LABELS[b.tier]}"
            low = prof.low_confidence_dims(self.conn, b.name)
            if low and b.tier != "llm_guess":
                line += f" (can't tell: {', '.join(low)})"
            lines.append(line)
        return _one("\n".join(lines))

    # --- /blend (unblinded) -----------------------------------------------------

    def _blend(self, text: str) -> list[Reply]:
        if not text.strip():
            return _one(BLEND_HINT)
        parsed = parser.parse_request(text, self.json_llm)
        if parsed is None:
            return _one(BLEND_HINT)
        known = self._known()
        res = parser.resolve_bottles(parsed.bottles, list(known))
        if res.ambiguous:
            lines = [f"'{n}' could be: {', '.join(opts)}" for n, opts in res.ambiguous.items()]
            return _one("\n".join(lines) + "\nBe more specific.")
        if res.unknown:
            names = ", ".join(res.unknown)
            return _one(f"I don't know: {names}. Score each with /profile <name> first.")
        goal, exclude, error = self._resolve_goal(parsed.goal, known)
        if error:
            return error
        names = list(dict.fromkeys(res.matched[n] for n in parsed.bottles))
        candidates = [known[n] for n in names if n != exclude]
        result = rank_blends(candidates, goal, self.cfg)
        if not result.proposals:
            return self._no_blend_reply(result, parsed.goal)
        rid = store.create_blend_record(
            self.conn, candidates, goal, self.cfg, result, goal_name=parsed.goal
        )
        top = result.proposals[0]
        facts = explainer.facts_for(top, result, goal, parsed.goal, candidates)
        explanation, mode = explainer.explain(facts, self.text_llm)
        self._modes[rid] = mode
        lines = [f"Top blends for '{parsed.goal}':"]
        for i, p in enumerate(result.proposals, start=1):
            lines.append(f"{i}. {_shares_text(dict(zip(p.bottles, p.shares)))}")
        goal_arg = parsed.goal if parsed.goal in PRESETS else f'like "{parsed.goal[5:]}"'
        lines += ["", explanation, "", f"To test it blind, run /flight {goal_arg}", "Tried #1? Rate it:"]
        stars = [Button(str(n), f"s:{rid}:{n}") for n in range(1, 6)]
        return [Reply("\n".join(lines), [stars])]

    def _star(self, rest: str) -> list[Reply]:
        rid, stars = (int(x) for x in rest.split(":"))
        store.add_rating(self.conn, rid, stars=stars, excluded_from_eval=True)
        return _one(f"Logged {stars} stars. This was unblinded, so it doesn't count toward Gate 1.")

    # --- /flight ----------------------------------------------------------------

    def _flight(self, args: str) -> list[Reply]:
        goal_name = parser.parse_goal(args)
        if goal_name is None:
            return _one(f"I didn't understand that goal. Use one of: {', '.join(PRESETS)}, or: like \"Bottle\"")
        known = self._known()
        eligible = [b for b in known.values() if b.tier in ELIGIBLE_TIERS]
        if len(eligible) < 2:
            return _one("I need at least two scored bottles. Score them with /profile <name>.")
        goal, exclude, error = self._resolve_goal(goal_name, known)
        if error:
            return error
        candidates = [b for b in eligible if b.name != exclude]
        result = rank_blends(candidates, goal, self.cfg)
        if not result.proposals:
            return self._no_blend_reply(result, goal_name)
        rid = store.create_blend_record(
            self.conn, candidates, goal, self.cfg, result, goal_name=goal_name
        )
        fid = flight.build_flight(
            self.conn,
            rid,
            duplicate=self.rng.random() < self.duplicate_rate,
            rng=self.rng,
            pour_ml=self.pour_ml,
        )
        lines = [f"Flight #{fid} for '{goal_name}'. Pour these three glasses:"]
        codes = []
        for item in flight.pour_instructions(self.conn, fid):
            pours = " + ".join(f"{ml:g} ml {name}" for name, ml in item["ml"].items())
            lines.append(f"{item['position']}. Glass {item['code']}: {pours}")
            codes.append(item["code"])
        lines += ["", explainer.tasting_recipe(self.pour_ml), "", "Tap the glasses from best to worst:"]
        self._ranking = {"flight_id": fid, "order": []}
        return [Reply("\n".join(lines), [[Button(c, f"r:{fid}:{c}") for c in codes]])]

    def _flight_row(self, fid: int):
        row = self.conn.execute("SELECT * FROM flights WHERE id = ?", (fid,)).fetchone()
        return row

    def _rank_tap(self, rest: str) -> list[Reply]:
        fid_text, code = rest.split(":")
        fid = int(fid_text)
        row = self._flight_row(fid)
        if row is None:
            return _one("That flight isn't available.")
        if row["ranked"]:
            return _one("That flight is already ranked.")
        codes = [r["code"] for r in self.conn.execute(
            "SELECT code FROM glasses WHERE flight_id = ? ORDER BY position", (fid,)
        )]
        if code not in codes:
            return _one("That glass isn't part of this flight.")
        if self._ranking is None or self._ranking["flight_id"] != fid:
            self._ranking = {"flight_id": fid, "order": []}
        order = self._ranking["order"]
        if code in order:
            return _one(f"You already ranked {code}. Tap the next glass.")
        order.append(code)
        if len(order) < len(codes):
            remaining = [c for c in codes if c not in order]
            text = f"{ORDINALS[len(order)]} so far: {code}. Tap the next best glass."
            return [Reply(text, [[Button(c, f"r:{fid}:{c}") for c in remaining]])]
        flight.record_ranking(self.conn, fid, {c: i + 1 for i, c in enumerate(order)})
        self._ranking = None
        return self._reveal(fid, row)

    def _reveal(self, fid: int, flight_row) -> list[Reply]:
        revealed = flight.reveal(self.conn, fid)
        lines = ["Revealed, best to worst:"]
        for r in revealed:
            lines.append(
                f"{ORDINALS[r['rank']]} {r['code']} — {ARM_LABELS[r['arm']]} "
                f"({_shares_text(r['shares'])})"
            )
        replies = [Reply("\n".join(lines))]
        rid = flight_row["record_id"]
        rec = store.get_blend_record(self.conn, rid)
        result = store.replay(self.conn, rid)
        proposal = result.proposals[flight_row["proposal_index"]]
        goal = Goal(rec["goal"]["target"], rec["goal"]["weights"])
        if flight_row["kind"] == "standard":
            bottles = [Bottle(b["name"], b["profile"], b["tier"]) for b in rec["bottles"]]
            facts = explainer.facts_for(
                proposal, result, goal, rec["goal"].get("name") or "balanced", bottles
            )
            text, mode = explainer.explain(facts, self.text_llm)
            self._modes[rid] = mode
            replies.append(Reply(
                "Why the engine suggested this:\n" + text + "\n\nDid that match what you tasted?",
                [[Button("Yes", f"m:{rid}:y"), Button("No", f"m:{rid}:n")]],
            ))
        engine_rank = next(r["rank"] for r in revealed if r["arm"] == "E")
        if engine_rank == len(revealed):
            replies.append(self._low_rating_prompt(rid, proposal, goal))
        return replies

    def _low_rating_prompt(self, rid: int, proposal, goal: Goal) -> Reply:
        deviations = []
        for i, d in enumerate(DIMS):
            if d in goal.target and proposal.predicted.get(d) is not None:
                deviations.append((abs(proposal.predicted[d] - goal.target[d]), -i, d))
        top = [d for _, _, d in sorted(deviations, reverse=True)[:4]]
        rows = [[Button(explainer.DIM_LABELS[d], f"d:{rid}:{d}")] for d in top]
        rows.append([Button("None, just an off night", f"d:{rid}:none")])
        return Reply("The engine blend came last. Which dimension was off?", rows)

    def _prose_match(self, rest: str) -> list[Reply]:
        rid_text, answer = rest.split(":")
        rid = int(rid_text)
        store.add_rating(
            self.conn,
            rid,
            explanation_mode=self._modes.get(rid, "template"),
            prose_match=answer == "y",
        )
        return _one("Thanks, logged.")

    def _dimension(self, rest: str) -> list[Reply]:
        rid_text, dim = rest.split(":")
        rid = int(rid_text)
        if dim == "none":
            store.add_rating(self.conn, rid, tags=("off_night",))
            return _one("Noted as an off night.")
        if dim not in DIMS:
            raise ValueError(dim)
        label = explainer.DIM_LABELS[dim]
        return [Reply(
            f"Too much or too little {label}?",
            [[Button("Too much", f"t:{rid}:{dim}:much"), Button("Too little", f"t:{rid}:{dim}:little")]],
        )]

    def _direction(self, rest: str) -> list[Reply]:
        rid_text, dim, which = rest.split(":")
        if dim not in DIMS or which not in {"much", "little"}:
            raise ValueError(rest)
        store.add_rating(self.conn, int(rid_text), dimension=dim, direction=f"too_{which}")
        return _one("Logged. Thanks.")

    # --- /scoreboard and /history ----------------------------------------------

    def _scoreboard(self) -> list[Reply]:
        g = scoreboard.gate1(self.conn)
        lines = [
            f"Gate 1: {g.status} — {g.n} of {scoreboard.GATE_FLIGHTS} complete flights",
            f"Engine blend ranked first in {g.e_first} (needs {scoreboard.GATE_E_FIRST}) and above "
            f"the split in {g.e_beats_s} (needs {scoreboard.GATE_E_BEATS_S}).",
        ]
        rate = scoreboard.running_win_rate(self.conn)
        if rate is not None:
            lines.append(f"Running win rate across all flights: {rate:.0%}")
        noise = scoreboard.noise_gate(self.conn)
        lines.append(
            f"Noise check: {noise.n_far} of {noise.n_duplicates} duplicate flights ranked the "
            f"identical glasses far apart ({'noisy' if noise.noisy else 'ok'})."
        )
        if g.recommendation:
            lines.append(f"Per KILL.md: {g.recommendation.replace('_', ' ')}.")
        return _one("\n".join(lines))

    def _history(self) -> list[Reply]:
        flights = self.conn.execute(
            "SELECT id, ts, kind, ranked FROM flights ORDER BY id DESC LIMIT 10"
        ).fetchall()
        if not flights:
            return _one("No flights yet. Start one with /flight.")
        lines = []
        for f in flights:
            line = f"#{f['id']} {f['ts'][:10]} {f['kind']}: "
            if f["ranked"]:
                rank = self.conn.execute(
                    "SELECT rank FROM glasses WHERE flight_id = ? AND arm = 'E'", (f["id"],)
                ).fetchone()["rank"]
                line += f"E ranked {ORDINALS[rank]}"
            else:
                line += "not ranked yet"
            lines.append(line)
        return _one("\n".join(lines))
