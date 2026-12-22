# blendbot: Whiskey Blend Advisor (Telegram) — Design

Date: 2026-12-21
Status: Draft for review

## 1. Purpose

A private Telegram bot that, given two or more inexpensive whiskeys you own, proposes
blend ratios likely to taste better than any single bottle, and explains why. It also
gives you a tasting recipe so you can verify each suggestion with a small test blend.

The bot generates hypotheses; the human tasting is the ground truth. Every suggested
blend and its rating is logged so the engine can be improved later.

### Non-goals (v1)

- Cocktail recipes or drink suggestions.
- Scraping third-party whisky sites (Whiskybase and similar forbid it in their terms).
- Learning a personal preference model from ratings (approach "C"; the data is
  collected from day one so it can be added later).
- Multi-user support, a web UI, or a local-LLM fallback.

## 2. Key decisions

| Decision | Choice | Reason |
|---|---|---|
| Blend logic | Deterministic engine over flavor vectors | Reproducible, testable, and independent of LLM quality |
| LLM role | Parse text to JSON; explain results in prose | Small open models are sufficient for this; the LLM never produces numbers |
| LLM provider | Open-weight model via a free hosted API (Groq first) behind a swappable interface | Free, fast, no local inference load; interface allows switching provider |
| LLM failure | Rigid command syntax plus templated explanation | Bot always returns a usable answer |
| Host | Raspberry Pi 4 (8 GB), own systemd service | Always on, free; bot and engine are lightweight |
| Seed data | Wishart 86-distillery Scotch dataset (12 flavor dimensions, 0-4) | Free, numeric, citable |
| Language | Python | python-telegram-bot ecosystem, easy on aarch64 |

## 3. Architecture

```
Telegram -> bot (python-telegram-bot, long polling)
               |
   +-----------+-------------+-------------+
   v           v             v             v
 parser      engine        store        explainer
 (LLM->JSON) (pure math)   (SQLite)     (LLM or template)
   +--- llm: complete_json(prompt, schema), provider-swappable ---+
```

- **bot**: Telegram handlers only; no business logic. Long polling, so no inbound ports.
  Responds only to an allowlisted Telegram user ID.
- **llm**: single function `complete_json(prompt, schema)`. Returns `None` on timeout,
  rate limit, or schema-validation failure. Provider chosen by config.
- **parser**: text to `{bottles: [...], goal: ...}`. On `None`, the bot requires the rigid
  syntax `/blend "Bottle A" "Bottle B" <goal>`.
- **engine**: pure functions, no network, database, or LLM access.
- **store**: SQLite (`bottles`, `blends`, `ratings`).
- **explainer**: turns engine output into a short paragraph; template fallback if LLM
  returns `None`.

Rule: the LLM never touches numbers. The engine and store are authoritative.

## 4. Data model

### Flavor vector: 17 dimensions, each 0-4

- Wishart (12): body, sweetness, smoky, medicinal, tobacco, honey, spicy, winey, nutty,
  malty, fruity, floral.
- Added (2): vanilla_caramel, oak_char. Wishart covers Scotch only; these are needed to
  characterize bourbon and many cheap blends.
- Flaw (3): heat, thinness, bitterness.

Dimensions missing from a stored profile (for example the 2 added dimensions on
Wishart-seeded bottles) are treated as unknown, not zero, and reduce the confidence note.

### Tables

- `bottles`: id, name, abv, type, `profile` (JSON of the 17 values plus `dims_version`),
  `source` (`wishart` | `llm_guess` | `user`), `confirmed` (bool).
- `blends`: id, component bottle ids and ratios, goal, engine version, predicted score,
  created_at.
- `ratings`: blend id, stars (1-5), tags (subset of: too_smoky, too_thin, too_hot, great),
  created_at.

### New-bottle onboarding

1. If the name matches a Wishart distillery, seed from it and tell the user this is the
   distillery profile, not necessarily the specific bottling.
2. Otherwise the LLM pre-fills a guess for all 17 dimensions (`source = llm_guess`).
3. The bot shows the guess as a card with +/- buttons per dimension and a Confirm button.
   Confirming sets `source = user`.
4. If the LLM fails, the card starts from neutral defaults for manual adjustment.

Unconfirmed profiles are flagged in blend output.

## 5. Engine

Pure function: bottle vectors plus a goal in, ranked blends out.

### Goals

- Presets (smoother, smokier, fruitier, sweeter, spicier, balanced), each a weighted
  target vector defined in config.
- "Taste like X": a reference bottle's profile becomes the target.

### Mixing model

Power mean per dimension: `m_d = (sum_i w_i * v_id^p_d)^(1/p_d)`.

- `p = 1` (linear) for body, sweetness, heat and other predictable dimensions.
- `p` approximately 2-3 for smoky and medicinal, so a small share of a peated bottle
  weighs more than its volume share.
- Exponents live in config and are expected to be tuned from tasting ratings; initial
  values are educated estimates.

### Scoring

`score = -(weighted distance to target) - lambda * flaw_penalty`, where the flaw penalty
is computed on the blend's heat, thinness, and bitterness.

### Search

- All ratio combinations of 2-4 bottles in 5% steps, each component at least 10%
  (fewer than ~1,000 combinations).
- Configurable cap on strongly peated components.
- Baseline check: each bottle is also scored alone. A blend is suggested only if it beats
  the best single bottle by a configured margin; otherwise the bot says so.

### Output

Top 3 distinct blends (near-duplicates removed), each with ratios, change versus the best
single bottle (flaws before and after), a confidence note (unconfirmed profiles, small
margin), and a tasting recipe, for example: "mix 70/20/10 ml, rest 10 minutes, taste
against the base bottle."

## 6. Bot flow

- Plain message or `/blend`: parse, resolve bottles (onboarding if unknown), run engine,
  explain, reply.
- `/bottles`: list and edit profiles.
- Each result has a "Tried it" button leading to a 1-5 star prompt plus quick tags.
  The bot never prompts unprompted for ratings.
- `/history`: past blends with ratings.

## 7. Error handling

| Failure | Behavior |
|---|---|
| LLM down, rate-limited, or invalid JSON | Rigid syntax and template explanation |
| Ambiguous bottle name | Inline buttons to choose |
| No blend beats best single bottle | Bot says so |
| Missing LLM API key at startup | Start in degraded no-LLM mode; log a warning |
| Database error | Fail loudly and log; never guess |

## 8. Security

- Single-user allowlist by Telegram user ID.
- Secrets in an environment file with mode `600`; none in the repository.
- Bottle names are data. LLM output is accepted only if it validates against the schema,
  with numeric values clamped to 0-4.

## 9. Testing

- Engine: unit tests plus property tests (weights sum to 1; blending a bottle with itself
  returns that bottle; heat decreases monotonically as a smoother bottle's share
  increases). Timing check on the target hardware: full search under 100 ms.
- Parser and explainer: mocked LLM with recorded fixtures; a small set of real-LLM calls
  run manually.
- Store: temporary SQLite database per test.
- Handlers: fake Telegram updates.

## 10. Deployment

A `blendbot.service` systemd unit with `Restart=on-failure` and a `MemoryMax` limit so it
cannot starve other services on the host. Database under `~/.blendbot/` with a nightly
SQLite `.backup`. Updates by `git pull` and service restart.

## 11. Future work (not in v1)

- Preference learning from ratings (fit the per-dimension exponents and goal weights).
- Optional local or self-hosted LLM fallback.
- Additional seed data from sources whose terms permit it.
