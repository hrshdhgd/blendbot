# blendbot: Whiskey Blend Advisor — Hardened Plan

Date: 2026-12-21
Status: Draft for review. Supersedes the scope and engine sections of
`2026-12-21-whiskey-blend-bot-design.md` after an adversarial review.

## Framing: what the review found

The original design held up on scope, on keeping the LLM away from the numbers, and on the
instinct to log every blend and rating. It did not hold up on three points, and the review
ended early (after two rounds) because both rounds converged on the same crack:

1. There was no way to tell whether the engine's blends beat simply pouring the best bottle
   or an equal split, and no result that would stop the project.
2. The flavor vectors for cheap bottles had no trustworthy source. Wishart covers 86 Scotch
   single-malt distilleries, not cheap blends or bourbons.
3. A disappointing tasting could not be traced to a cause (wrong profile, wrong mixing
   assumption, wrong goal, or an off night).

The project is therefore reframed. blendbot is an **experiment runner first and a blend
recommender second**. The engine is a replaceable component that must keep winning blind
tastings to stay.

## 1. Purpose and success criterion

Given two or more inexpensive whiskeys the user owns, propose blend ratios that taste better
than pouring the best single bottle or an equal split, and give a tasting recipe.

Success is measured only by blind flights (section 3). Unblinded ratings are logged but never
count as evidence that the engine works.

### Non-goals (v1)

- Cocktails or drink suggestions.
- Scraping third-party whisky sites (their terms forbid it).
- A general preference-learning model. Only a handful of engine parameters may be fitted from
  logged flights, and only through the promotion gate in section 4.
- Multi-user support, a web UI, or a local-LLM fallback.

## 2. Confirmed constraints

- The user tastes every recommended blend and reports back.
- The user does not have an external source for cheap-bottle flavor scores, so the user
  scores bottles themselves (section 5).
- Open-weight LLM via a free hosted API (Groq first), behind a swappable interface. The LLM
  parses text and restates engine facts. It never produces numbers.
- Hosted on a Raspberry Pi 4 (8 GB) as a systemd service, alongside other services.
- Before any code: the user hand-tests whether blending beats the better bottle at all
  (two bottles, neat vs 50/50, three coded glasses).

## 3. Core loop: the blind flight

Each `/flight` produces three glasses of 20-25 ml:

- **E:** the engine's recommended blend.
- **B:** the best single input bottle, poured straight.
- **S:** an equal split of the same input bottles. If the engine's ratio is close to equal,
  S is replaced by a clearly different ratio so E and S stay distinct.

Procedure:

1. The bot assigns each glass a random code and a shuffled order, and gives pour recipes as
   one-time messages. The user labels glasses with tape, shuffles them, tastes, and forced-
   ranks them 1st/2nd/3rd. Stars and tags are optional.
2. About one flight in five, one baseline is replaced by a duplicate of another glass. How
   far apart the user ranks identical glasses measures the user's own noise.
3. Only after ranking does the bot reveal the mapping, then the explanation (section 9).
4. If someone else can pour, that is stronger blinding. Self-pouring is allowed and logged
   as `blinding_quality=self`.

Unblinded "I just tried the suggestion" ratings are stored with an `excluded_from_eval` flag
and never feed tuning or the scoreboard.

## 4. Kill gate and champion/challenger

A `KILL.md` is committed to the repository **before the first flight**, containing:

- **Gate 1 (after 12 flights):** continue only if E ranks first in at least 7 of 12 (chance
  is 1/3, so this is roughly p = 0.07) and E beats S head to head in at least 8 of 12.
  This is deliberately loose for a hobby project. Continue collecting to 20 flights before
  calling the engine proven.
- **Noise gate:** if the user ranks duplicate glasses far apart in more than half the
  duplicate flights, ratings are too noisy to train on. Stop using them for tuning.
- **On failure:** stop engine work. Freeze blendbot as a blend logbook (the user picks
  ratios; the bot records pours, ratings and notes) and keep the parser and explainer.
  If E beats S but not B, reduce the project to a single-bottle recommender.

A `results.tsv` records the engine's running blind win rate per the project's program.md.

The current engine is the **champion**. Any change (a new dimension, an exponent, a flaw
penalty, an interaction term, or a different model) is a **challenger**. It takes the engine
slot in blind flights against the champion plus one baseline and must clear the same gate
to be promoted; otherwise it is reverted. The first planned challenger is a Scheffé
quadratic mixture model fitted from the user's own tastings, using simplex-centroid test
blends (pure bottles, 50/50 pairs, thirds, centroid) with equal split always included.

## 5. Bottle profiles: the user scores them

- **Starting dimensions (about 6):** sweet/vanilla, smoke, oak, fruit, heat, body. Further
  dimensions are activated only when the user's tasting notes and tags keep mentioning them.
- **`/profile <bottle>`:** a guided tasting with one inline-keyboard row per dimension
  (0-4, plus "can't tell"), with a short anchor description beside each button (for
  example, heat 0 = "water-like", heat 4 = "burns the back of the throat"). Takes about two
  minutes per bottle. "Can't tell" is stored as unknown.
- **Pantry anchor kit:** on first run the user tastes a few cheap references to fix what a
  "4" means on dimensions with no reference data: vanilla extract in water (vanilla), a
  charred toast crumb in water (oak), 40% vodka (heat), plain water (thinness), strong black
  tea (bitterness).
- **Seed and LLM data:** Wishart data is not used for cheap bottles; it may be offered only
  as a prior for Scotch malts and is never presented as a score. The LLM may pre-fill a
  guess as a default that the user must confirm or change before it is used.
- **Provenance and uncertainty:** each value stores `source` (`tasted`, `wishart`,
  `llm_guess`) and a standard deviation (default 1.0 for tasted, 1.5 for an unconfirmed LLM
  guess). Output lists the low-confidence dimensions.

## 6. Engine v0 (deliberately small)

Pure function: bottle vectors and a goal in, ranked blends out.

- **Mixing:** plain weighted average of component vectors.
- **Score:** weighted distance to the goal vector. A hard cap on any one component (80%; raised from 60% so a 2-bottle blend can differ clearly from an equal split).
- **Goals:** presets (smoother, smokier, fruitier, sweeter, spicier, balanced) as weighted
  target vectors in config, or "taste like X" (a reference bottle's profile).
- **Search:** all ratio combinations of 2-4 bottles in 5% steps, each at least 10%.
- **Suggest only when it wins:** a blend is proposed only if it beats the best single bottle
  by a provisional margin held in config; otherwise the bot says no blend helps.
- **Added complexity** (power-mean exponents, a flaw penalty, a peat cap, extra dimensions,
  interaction terms) is allowed only when logged tags show a recurring failure it would
  fix (for example "peat masks fruit" across several flights), and only as a challenger
  through the gate in section 4.

## 7. Trust tiers and unknowns

- Every bottle is tagged `measured` (user-scored), `wishart`, or `llm_guess`.
- A blend is ranked only if every bottle is at least `wishart` tier and no required
  dimension is unknown. Blends involving unconfirmed LLM guesses are excluded or shown
  separately, never silently scored.
- An unknown dimension is never treated as zero or NaN. A test enforces this: a bottle with
  unknown dimensions cannot win a blend over an otherwise identical bottle with known ones.
- The confidence note states the weakest tier in plain words, for example "2 of 3 bottles
  are LLM guesses; treat this as a starting point."
- The engine's rankings are compared against the user's flight results; the engine is trusted
  for ranking only once that check passes (the Gate 1 result).

## 8. Records and diagnostics

- **Immutable blend record**, written before any proposal is sent: id, timestamp, config
  hash, full config (deduplicated by hash), each bottle's vector copied by value with
  provenance, ratios, predicted vector, predicted score with per-dimension contributions.
  Profiles and configs are append-only; an edit creates a new version.
- Rating buttons carry the record id; a rating cannot be stored without a valid record.
- `replay(record_id)` reruns the engine from the stored snapshot; a test asserts it
  reproduces the stored ratios exactly.
- **After a low rating (3 stars or less or ranked last):** one tap-only prompt, "which
  dimension was off?" (the four dimensions where the prediction deviated most from the goal,
  plus "none, just off tonight"), then direction (too much / too little).
- **Context fields** on each rating: palate state (fresh / tired / after food or coffee).
  About every ten tastings, the user re-rates a fixed anchor blend; its drift estimates
  palate noise.
- **Monthly report** (plain SQL): mean signed complaint per dimension by config hash,
  by bottle, and by number of bottles in the blend, plus anchor variance.
- **One change per config hash.** When testing a new hypothesis, the old config runs in
  parallel on half the proposals (assigned by hash of the record id).

## 9. Explanations

- The engine emits a structured facts object (ratios, bottle attributes, the rule or
  objective term behind each ratio).
- The LLM may only paraphrase the facts. A post-check rejects any flavor descriptor or ratio
  not in the facts and falls back to the template.
- The tasting recipe comes from a fixed template, never from the LLM.
- Rate first, explain after: the user ranks glasses before any rationale is shown. Afterwards
  the bot asks "did the explanation match what you tasted?" (y/n).
- Each rating logs whether the explanation was LLM or template.

## 10. Architecture and data model

Unchanged from the original design: `bot` (python-telegram-bot, long polling, single-user
allowlist), `llm` (`complete_json`, provider-swappable, returns `None` on failure), `parser`,
`engine` (pure), `store` (SQLite), `explainer` (LLM with template fallback). Rigid
`/blend "A" "B" goal` syntax is the fallback when the LLM is unavailable.

Tables: `bottles` (profile values with provenance and standard deviation), `configs`,
`blend_records`, `flights`, `glasses` (flight id, arm E|B|S|duplicate, code, rank, stars,
tags, engine version, input bottles, `blinding_quality`, `excluded_from_eval`), and
`ratings` (record id, tags, direction, palate state, explanation mode, prose-match y/n).

Security, deployment (`blendbot.service` with `Restart=on-failure` and `MemoryMax`, nightly
SQLite backup), and the testing approach (engine unit and property tests, mocked-LLM
fixtures, temporary SQLite, fake Telegram updates) are unchanged, with the new tests above.

## 11. Build order

0. **Before code:** the user's manual neat-vs-50/50 blind test with two bottles.
1. **Data core and flight protocol:** schema, blend records, `/flight`, scoreboard,
   `KILL.md`, `results.tsv`.
2. **Bottle profiling:** `/profile`, anchor kit, provenance and trust tiers.
3. **Engine v0** and its tests.
4. **Parser and explainer** with the facts-only check and rate-first flow.
5. **Gate 1** after 12 flights; decide continue, simplify, or freeze as a logbook.

## 12. Acknowledged risks

- **Statistical power is low.** One palate and 12 flights give weak evidence; Gate 1 is
  loose by design, and the 20-flight follow-up exists for that reason.
- **Self-blinding is weaker than someone else pouring.** It is logged, not hidden.
- **The engine may only pick good bottles** rather than good ratios; the gate's B-versus-S
  comparison is designed to expose this.
- **Scale drift in the user's own scoring.** Mitigated by the anchor kit and the periodic
  anchor re-rating, not eliminated.
- **Free-tier LLM terms can change.** The fallback keeps the bot usable; each reply logs
  which mode was used so degradation is visible.
- **Wording in the original non-goals** conflicted with tuning from ratings; resolved here
  by limiting fitted parameters to those promoted through the gate.
- **Deferred:** automatic refitting of bottle vectors from ratings, and the mixture-model
  challenger beyond its first trial.
- **Wishart licensing** has not been checked and is another reason it is not vendored.
