# KILL.md — pre-registered stop rules

Committed before the first flight. Do not edit these thresholds after seeing flight results.
Source: `docs/superpowers/specs/2026-12-21-whiskey-blend-bot-hardened-plan.md`, sections 3-4.

## Gate 1 (after 12 complete flights)

A complete flight has all three arms (E engine blend, B best single bottle, S split), is blind,
fully ranked, and not excluded from evaluation.

Continue only if both hold:

- E ranks first in at least 7 of 12 flights (chance is 1/3; about p = 0.07).
- E ranks above S in at least 8 of 12 flights.

This is deliberately loose for a hobby. Keep collecting to 20 flights before calling the
engine proven.

## Noise gate

Duplicate-glass flights replace S with a second pour of B. If the two identical glasses are
ranked first and last (two places apart) in more than half of at least 3 duplicate flights,
ratings are too noisy to tune on. Stop using them for tuning.

## On failure

- Stop engine work and freeze blendbot as a blend logbook (parser and explainer stay).
- If E beats S but not B, reduce the project to a single-bottle recommender.

## Unblinded ratings

Unblinded "I just tried it" ratings are stored with `excluded_from_eval` and never count
toward any gate.
