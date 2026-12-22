# blendbot

A private Telegram bot for blending cheap whiskeys. It runs blind three-glass flights
(engine blend vs best single bottle vs equal split) and keeps the engine only while it keeps
winning. See `docs/superpowers/specs/2026-12-21-whiskey-blend-bot-hardened-plan.md`.

```
uv venv .venv && uv pip install -e ".[dev]"
.venv/bin/python -m pytest
```
