import asyncio
from pathlib import Path

import pytest
from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

from blendbot import store
from blendbot import telegram_bot as tb
from blendbot.service import Button, Reply

ENV = {"TELEGRAM_BOT_TOKEN": "123456:ABC-DEF", "BLENDBOT_USER_ID": "42"}


# --- settings -------------------------------------------------------------------


def test_settings_from_a_minimal_environment():
    s = tb.load_settings(ENV)
    assert s.token == "123456:ABC-DEF" and s.user_id == 42
    assert s.groq_api_key is None and s.degraded is True
    assert s.db_path == Path.home() / ".blendbot" / "blendbot.db"


def test_settings_with_groq_key_and_custom_db():
    s = tb.load_settings({**ENV, "GROQ_API_KEY": "gk", "BLENDBOT_DB": "/tmp/x.db"})
    assert s.degraded is False and s.groq_api_key == "gk" and s.db_path == Path("/tmp/x.db")


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"BLENDBOT_USER_ID": "42"},
        {"TELEGRAM_BOT_TOKEN": "t"},
        {"TELEGRAM_BOT_TOKEN": "t", "BLENDBOT_USER_ID": "not-a-number"},
        {"TELEGRAM_BOT_TOKEN": "", "BLENDBOT_USER_ID": "42"},
    ],
)
def test_missing_or_bad_required_settings_fail_loudly(env):
    with pytest.raises(tb.SettingsError):
        tb.load_settings(env)


# --- service wiring -----------------------------------------------------------------


def test_service_runs_without_llm_in_degraded_mode():
    conn = store.connect(":memory:")
    try:
        svc = tb.build_service(tb.load_settings(ENV), conn)
        assert svc.json_llm is None and svc.text_llm is None
        assert svc.allowed_user_id == 42
    finally:
        conn.close()


def test_service_gets_separate_json_and_prose_providers_when_keyed():
    conn = store.connect(":memory:")
    try:
        svc = tb.build_service(tb.load_settings({**ENV, "GROQ_API_KEY": "gk"}), conn)
        assert svc.json_llm.json_mode is True
        assert svc.text_llm.json_mode is False
    finally:
        conn.close()


# --- replies -> telegram -------------------------------------------------------------


def test_plain_reply_has_no_keyboard():
    assert tb.to_markup(Reply("hi")) is None


def test_buttons_become_inline_keyboard_rows():
    markup = tb.to_markup(Reply("pick", [[Button("0", "p:0"), Button("1", "p:1")], [Button("x", "p:x")]]))
    rows = [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]
    assert rows == [[("0", "p:0"), ("1", "p:1")], [("x", "p:x")]]


def test_callback_data_over_the_telegram_limit_is_refused():
    with pytest.raises(ValueError):
        tb.to_markup(Reply("pick", [[Button("x", "d:" + "a" * 70)]]))


def test_send_replies_sends_each_reply_in_order():
    sent = []

    async def send(text, markup):
        sent.append((text, markup))

    replies = [Reply("one"), Reply("two", [[Button("b", "p:1")]])]
    asyncio.run(tb.send_replies(send, replies))
    assert [t for t, _ in sent] == ["one", "two"]
    assert sent[0][1] is None and sent[1][1] is not None


def test_send_replies_with_nothing_to_send_is_a_no_op():
    async def send(text, markup):
        raise AssertionError("should not send")

    asyncio.run(tb.send_replies(send, []))


def test_args_are_everything_after_the_command_word():
    assert tb.args_from('/blend "A" "B" smoother') == '"A" "B" smoother'
    assert tb.args_from("/flight@my_bot like \"Ref\"") == 'like "Ref"'
    assert tb.args_from("/bottles") == ""


# --- application ------------------------------------------------------------------


def test_application_registers_every_command_plus_text_and_buttons():
    conn = store.connect(":memory:")
    try:
        svc = tb.build_service(tb.load_settings(ENV), conn)
        app = tb.build_application(tb.load_settings(ENV), svc)
        handlers = [h for group in app.handlers.values() for h in group]
        commands = {c for h in handlers if isinstance(h, CommandHandler) for c in h.commands}
        assert commands == set(tb.COMMANDS)
        assert any(isinstance(h, MessageHandler) for h in handlers)
        assert any(isinstance(h, CallbackQueryHandler) for h in handlers)
    finally:
        conn.close()


# --- every real button fits Telegram's limits ------------------------------------------


def test_every_button_the_service_produces_converts_to_telegram_markup():
    import random

    from blendbot.engine import DIMS
    from blendbot.service import BlendService

    conn = store.connect(":memory:")
    try:
        prof = lambda **d: {**{k: 2.0 for k in DIMS}, **d}  # noqa: E731
        store.add_bottle(conn, "Hot", prof(heat=4.0, body=3.0, sweet_vanilla=3.0), "tasted")
        store.add_bottle(conn, "Thin", prof(heat=0.0, body=1.0, sweet_vanilla=1.0), "tasted")
        store.add_bottle(conn, "Ref", prof(heat=1.6, body=1.8, sweet_vanilla=1.8), "tasted")
        svc = BlendService(conn, allowed_user_id=42, rng=random.Random(3), duplicate_rate=0.0)

        seen = []
        seen += svc.command(42, "profile", "Some Very Long Bottle Name For Testing")
        seen += svc.command(42, "blend", '"Hot" "Thin" like "Ref"')
        flight_replies = svc.command(42, "flight", 'like "Ref"')
        seen += flight_replies
        fid = conn.execute("SELECT MAX(id) FROM flights").fetchone()[0]
        codes = {
            r["arm"]: r["code"]
            for r in conn.execute("SELECT arm, code FROM glasses WHERE flight_id = ?", (fid,))
        }
        for arm in "BSE":  # engine blend last, to trigger the low-rating prompt
            seen += svc.callback(42, f"r:{fid}:{codes[arm]}")
        low = [b.data for r in seen for row in r.buttons for b in row if b.data.startswith("d:")]
        seen += svc.callback(42, next(d for d in low if not d.endswith(":none")))

        assert len(seen) > 8
        for reply in seen:
            tb.to_markup(reply)  # raises if any callback_data is over the limit
    finally:
        conn.close()


# --- network quirks seen on the Pi (slow IPv6 lookups) and log hygiene -------------------

def test_ipv4_is_not_forced_unless_asked():
    assert tb.load_settings(ENV).force_ipv4 is False
    assert tb.http_transport(tb.load_settings(ENV)) is None


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_force_ipv4_flag_is_read_from_the_environment(value):
    s = tb.load_settings({**ENV, "BLENDBOT_FORCE_IPV4": value})
    assert s.force_ipv4 is True


def test_forced_ipv4_binds_the_http_transport_to_the_v4_wildcard():
    s = tb.load_settings({**ENV, "BLENDBOT_FORCE_IPV4": "1"})
    transport = tb.http_transport(s)
    assert transport is not None
    assert transport._pool._local_address == "0.0.0.0"


def test_ipv4_flag_reaches_the_groq_client():
    s = tb.load_settings({**ENV, "BLENDBOT_FORCE_IPV4": "1", "GROQ_API_KEY": "k"})
    conn = store.connect(":memory:")
    try:
        svc = tb.build_service(s, conn)
        assert svc.json_llm._client._transport._pool._local_address == "0.0.0.0"
    finally:
        conn.close()


def test_http_libraries_never_log_request_urls_because_they_contain_the_bot_token():
    import logging

    root = logging.getLogger()
    before = root.level
    root.setLevel(logging.INFO)  # as the running bot has it; otherwise the check is vacuous
    try:
        tb.configure_logging()
        assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
        assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    finally:
        root.setLevel(before)
        logging.getLogger("httpx").setLevel(logging.NOTSET)
        logging.getLogger("httpcore").setLevel(logging.NOTSET)


# --- the "/" command menu ------------------------------------------------------------------


def test_menu_lists_every_user_facing_command_with_valid_telegram_fields():
    import re

    names = [c for c, _ in tb.COMMAND_MENU]
    assert set(names) == set(tb.COMMANDS) - {"start"}
    assert len(names) == len(set(names))
    for name, description in tb.COMMAND_MENU:
        assert re.fullmatch(r"[a-z0-9_]{1,32}", name)
        assert 1 <= len(description) <= 256


def test_the_menu_is_registered_with_telegram_on_startup():
    class FakeBot:
        def __init__(self):
            self.commands = None

        async def set_my_commands(self, commands):
            self.commands = commands

    class FakeApp:
        bot = FakeBot()

    asyncio.run(tb.register_commands(FakeApp()))
    registered = FakeApp.bot.commands
    assert [(c.command, c.description) for c in registered] == list(tb.COMMAND_MENU)


def test_the_application_registers_the_menu_when_it_starts():
    settings = tb.load_settings(ENV)
    conn = store.connect(":memory:")
    try:
        app = tb.build_application(settings, tb.build_service(settings, conn))
        assert app.post_init is tb.register_commands
    finally:
        conn.close()


def test_the_blend_example_in_the_menu_works_without_an_llm():
    from blendbot import parser

    description = dict(tb.COMMAND_MENU)["blend"]
    example = description.split("/blend ", 1)[1]
    assert parser.parse_rigid(example) is not None
