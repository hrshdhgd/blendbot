import sqlite3
from datetime import date

import pytest

from blendbot import store
from blendbot.backup import backup, main

TODAY = date(2026, 12, 22)


def make_db(path):
    conn = store.connect(str(path))
    store.add_bottle(conn, "Alpha", {"sweet_vanilla": 2.0, "smoke": 1.0, "oak": 2.0, "fruit": 1.0, "heat": 2.0, "body": 2.0}, "tasted")
    conn.close()


def test_backup_is_a_consistent_copy_with_the_same_rows(tmp_path):
    db = tmp_path / "blendbot.db"
    make_db(db)
    out = backup(db, tmp_path / "bk", today=TODAY)
    assert out.name == "blendbot-2026-12-22.db"
    copy = sqlite3.connect(out)
    try:
        assert copy.execute("SELECT name FROM bottles").fetchall() == [("Alpha",)]
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        copy.close()


def test_backup_prunes_to_the_newest_keep_files(tmp_path):
    db = tmp_path / "blendbot.db"
    make_db(db)
    dest = tmp_path / "bk"
    dest.mkdir()
    for d in range(1, 11):
        (dest / f"blendbot-2026-12-{d:02d}.db").write_bytes(b"old")
    backup(db, dest, keep=3, today=TODAY)
    assert sorted(p.name for p in dest.iterdir()) == [
        "blendbot-2026-12-09.db",
        "blendbot-2026-12-10.db",
        "blendbot-2026-12-22.db",
    ]


def test_backup_of_missing_db_fails_and_leaves_no_partial_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup(tmp_path / "nope.db", tmp_path / "bk", today=TODAY)
    assert not list((tmp_path / "bk").glob("*")) if (tmp_path / "bk").exists() else True


def test_backup_directory_is_private(tmp_path):
    db = tmp_path / "blendbot.db"
    make_db(db)
    backup(db, tmp_path / "bk", today=TODAY)
    assert (tmp_path / "bk").stat().st_mode & 0o077 == 0


def test_main_reports_a_missing_db_with_exit_code_1(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "nope.db"), "--dest", str(tmp_path / "bk")]) == 1
    assert "nope.db" in capsys.readouterr().err
