# blendbot

A private Telegram bot for blending cheap whiskeys. It runs blind three-glass flights
(engine blend vs best single bottle vs equal split) and keeps the engine only while it keeps
winning. See `docs/superpowers/specs/2026-12-21-whiskey-blend-bot-hardened-plan.md`.

```
uv venv .venv && uv pip install -e ".[dev]"
.venv/bin/python -m pytest
```

## Running the bot

Configuration is read from the environment (keep it in an env file with `chmod 600`, never in git):

| Variable | Required | Meaning |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | token from @BotFather |
| `BLENDBOT_USER_ID` | yes | your numeric Telegram user id; every other user is ignored |
| `GROQ_API_KEY` | no | enables LLM parsing and explanations; without it the bot runs in degraded mode (rigid `/blend "A" "B" goal` syntax, template explanations) |
| `BLENDBOT_LLM_MODEL` | no | overrides the default Groq model |
| `BLENDBOT_FORCE_IPV4` | no | set to `1` on networks where IPv6 lookups stall (symptom: every Telegram request times out) |
| `BLENDBOT_DB` | no | SQLite path, default `~/.blendbot/blendbot.db` |

```
blendbot        # long polling, no inbound ports
```

Commands: `/profile <bottle>` (the AI suggests scores; you confirm or override), `/bottles`, `/flight [goal]`, `/blend`, `/scoreboard`, `/history`.
