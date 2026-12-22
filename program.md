# program.md — blendbot

## Goal metric

The engine's running blind win rate: the share of complete flights where E ranks first
(`blendbot.scoreboard.gate1`). Better means higher, judged only against `KILL.md`.

## Fair game to modify

- `src/blendbot/engine.py`, `config.py` (the champion engine and its config)
- everything else under `src/` while building

## Fixed / read-only

- `KILL.md` thresholds
- Recorded flights and ratings (append-only; never edit or delete rows)
- The hardened plan in `docs/superpowers/specs/`

## Loop for engine changes (champion vs challenger)

1. Propose one focused change (a dimension, exponent, penalty, or a different model).
2. Commit it behind a config version; the old config keeps running on half of proposals.
3. Run blind flights and read `/scoreboard`.
4. Keep (promote) only if it clears the same Gate 1 thresholds against the champion; otherwise revert.
5. Log one line to `results.tsv`: `commit<TAB>metric_value<TAB>status<TAB>description`
   with status `keep`, `discard`, or `crash`.

## Constraints

- No new runtime dependencies without a reason in the commit message.
- The LLM never produces numbers; the engine is a pure function.
- Simpler wins: removing complexity at equal results is always a win.
