"""Nightly SQLite backup using the online backup API (safe while the bot is running)."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path


def backup(db: Path, dest: Path, *, keep: int = 14, today: date | None = None) -> Path:
    db = Path(db)
    if not db.is_file():
        raise FileNotFoundError(db)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(dest, 0o700)
    out = dest / f"blendbot-{(today or date.today()).isoformat()}.db"
    tmp = out.with_suffix(".db.part")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.replace(tmp, out)
    for old in sorted(dest.glob("blendbot-*.db"))[:-keep]:
        old.unlink()
    return out


def main(argv: list[str] | None = None) -> int:
    default_db = Path(os.environ.get("BLENDBOT_DB") or Path.home() / ".blendbot" / "blendbot.db")
    p = argparse.ArgumentParser(prog="blendbot-backup")
    p.add_argument("--db", type=Path, default=default_db)
    p.add_argument("--dest", type=Path, default=default_db.parent / "backups")
    p.add_argument("--keep", type=int, default=14)
    args = p.parse_args(argv)
    try:
        out = backup(args.db, args.dest, keep=args.keep)
    except FileNotFoundError as exc:
        print(f"blendbot-backup: database not found: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
