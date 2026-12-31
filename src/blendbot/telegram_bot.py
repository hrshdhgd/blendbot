"""Telegram adapter: settings, wiring, and thin handlers around `BlendService`.

All behavior lives in the service. This module only converts between Telegram and plain
replies, so the long-polling bot opens no inbound ports.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from blendbot import llm, store
from blendbot.service import BlendService, Reply

log = logging.getLogger("blendbot")

COMMANDS = ("start", "help", "bottles", "profile", "blend", "flight", "scoreboard", "history")
# What Telegram shows when you type "/": (command, short description).
COMMAND_MENU = (
    ("profile", "Score a bottle (the AI suggests, you confirm)"),
    ("bottles", "List your bottles"),
    ("blend", 'Propose a blend: /blend "Buffalo Trace" "Old Forester" smoother'),
    ("flight", "Start a blind three-glass tasting"),
    ("scoreboard", "How the blends are doing so far"),
    ("history", "Recent blends and your ratings"),
    ("help", "What this bot does"),
)
CALLBACK_DATA_LIMIT = 64  # bytes, imposed by Telegram


class SettingsError(Exception):
    """Raised when required configuration is missing or malformed."""


@dataclass(frozen=True)
class Settings:
    token: str
    user_id: int
    db_path: Path
    groq_api_key: str | None
    llm_model: str
    force_ipv4: bool = False

    @property
    def degraded(self) -> bool:
        """No LLM key: the bot still works with rigid syntax and template explanations."""
        return self.groq_api_key is None


def load_settings(env: Mapping[str, str]) -> Settings:
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SettingsError("TELEGRAM_BOT_TOKEN is not set")
    try:
        user_id = int(env.get("BLENDBOT_USER_ID", ""))
    except ValueError:
        raise SettingsError("BLENDBOT_USER_ID must be your numeric Telegram user id") from None
    db = env.get("BLENDBOT_DB")
    return Settings(
        token=token,
        user_id=user_id,
        db_path=Path(db) if db else Path.home() / ".blendbot" / "blendbot.db",
        groq_api_key=env.get("GROQ_API_KEY") or None,
        llm_model=env.get("BLENDBOT_LLM_MODEL") or llm.DEFAULT_MODEL,
        force_ipv4=env.get("BLENDBOT_FORCE_IPV4", "").strip().lower() in {"1", "true", "yes"},
    )


def http_transport(settings: Settings, *, sync: bool = False):
    """A transport pinned to IPv4, or None for the default.

    Some networks (seen on a Raspberry Pi) take ~5 s to fail the IPv6 lookup, which exceeds
    python-telegram-bot's 5 s connect timeout and makes every request time out.
    """
    if not settings.force_ipv4:
        return None
    cls = httpx.HTTPTransport if sync else httpx.AsyncHTTPTransport
    return cls(local_address="0.0.0.0")


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # Request URLs contain the bot token; never let them reach the logs.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_service(settings: Settings, conn: sqlite3.Connection) -> BlendService:
    json_llm = text_llm = None
    if settings.groq_api_key:

        def provider(json_mode: bool) -> llm.GroqProvider:
            client = httpx.Client(timeout=15.0, transport=http_transport(settings, sync=True))
            return llm.GroqProvider(
                settings.groq_api_key, settings.llm_model, client=client, json_mode=json_mode
            )

        json_llm, text_llm = provider(True), provider(False)
    return BlendService(
        conn, allowed_user_id=settings.user_id, json_llm=json_llm, text_llm=text_llm
    )


# --- replies -> Telegram -------------------------------------------------------------


def to_markup(reply: Reply) -> InlineKeyboardMarkup | None:
    if not reply.buttons:
        return None
    rows = []
    for row in reply.buttons:
        for b in row:
            if len(b.data.encode()) > CALLBACK_DATA_LIMIT:
                raise ValueError(f"callback data too long for Telegram: {b.data!r}")
        rows.append([InlineKeyboardButton(b.label, callback_data=b.data) for b in row])
    return InlineKeyboardMarkup(rows)


async def send_replies(
    send: Callable[[str, InlineKeyboardMarkup | None], Awaitable[object]],
    replies: Sequence[Reply],
) -> None:
    for reply in replies:
        await send(reply.text, to_markup(reply))


def args_from(text: str) -> str:
    """Everything after the command word, with any `@botname` suffix already part of that word."""
    return text.partition(" ")[2].strip()


# --- handlers ---------------------------------------------------------------------


def _command_handler(service: BlendService, name: str):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user, message = update.effective_user, update.effective_message
        if user is None or message is None:
            return
        replies = service.command(user.id, name, args_from(message.text or ""))
        await send_replies(lambda t, m: message.reply_text(t, reply_markup=m), replies)

    return handler


def _text_handler(service: BlendService):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user, message = update.effective_user, update.effective_message
        if user is None or message is None:
            return
        replies = service.text(user.id, message.text or "")
        await send_replies(lambda t, m: message.reply_text(t, reply_markup=m), replies)

    return handler


def _callback_handler(service: BlendService):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None:
            return
        await query.answer()
        replies = service.callback(query.from_user.id, query.data or "")
        await send_replies(lambda t, m: query.message.reply_text(t, reply_markup=m), replies)

    return handler


async def register_commands(app: Application) -> None:
    """Publish the command list so Telegram offers it when you type "/"."""
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMAND_MENU])


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("unhandled error", exc_info=context.error)


def build_application(settings: Settings, service: BlendService) -> Application:
    def request() -> HTTPXRequest:
        transport = http_transport(settings)
        return HTTPXRequest(
            connect_timeout=20.0,
            read_timeout=20.0,
            write_timeout=20.0,
            pool_timeout=20.0,
            httpx_kwargs={"transport": transport} if transport else None,
        )

    app = (
        Application.builder()
        .token(settings.token)
        .request(request())
        .get_updates_request(request())
        .post_init(register_commands)
        .build()
    )
    for name in COMMANDS:
        app.add_handler(CommandHandler(name, _command_handler(service, name)))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _text_handler(service)))
    app.add_handler(CallbackQueryHandler(_callback_handler(service)))
    app.add_error_handler(_on_error)
    return app


def main() -> None:
    configure_logging()
    try:
        settings = load_settings(os.environ)
    except SettingsError as exc:
        print(f"blendbot: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    if settings.degraded:
        log.warning("GROQ_API_KEY is not set: running without an LLM (rigid syntax, template text)")
    settings.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = store.connect(str(settings.db_path))
    service = build_service(settings, conn)
    log.info("blendbot starting (llm=%s)", "off" if settings.degraded else settings.llm_model)
    build_application(settings, service).run_polling()


if __name__ == "__main__":
    main()
