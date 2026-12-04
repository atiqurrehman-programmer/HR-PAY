#!/usr/bin/env python3
"""Create and restore verified HRPAY SQLite backups safely."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("HR_DATA_DIR", str(ROOT / "data"))).expanduser()
DB_PATH = DATA_DIR / "hrpayroll.sqlite3"
BACKUP_DIR = Path(os.environ.get("HR_BACKUP_DIR", str(DATA_DIR / "backups"))).expanduser()
REQUIRED_TABLES = {"employees", "attendance", "leaves"}


def validate_database(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"Database file not found: {path}")
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=20) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError("Database integrity check failed")
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Invalid SQLite database: {exc}") from exc
    if not REQUIRED_TABLES.issubset(tables):
        raise ValueError("Not an HRPAY database: required HRPAY tables are missing")


def sqlite_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    with sqlite3.connect(str(source), timeout=30) as src, sqlite3.connect(str(destination), timeout=30) as dst:
        src.backup(dst)
        dst.execute("PRAGMA integrity_check")
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    validate_database(destination)


def create_backup(keep: int) -> Path:
    validate_database(DB_PATH)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-UTC")
    target = BACKUP_DIR / f"hrpayroll-{stamp}.sqlite3"
    sqlite_copy(DB_PATH, target)
    backups = sorted(BACKUP_DIR.glob("hrpayroll-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[max(1, keep):]:
        old.unlink(missing_ok=True)
    return target


def restore_backup(source: Path) -> Path:
    source = source.expanduser().resolve()
    validate_database(source)
    if not DB_PATH.exists():
        raise ValueError(f"Target HRPAY database does not exist: {DB_PATH}")
    validate_database(DB_PATH)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-UTC")
    safety = BACKUP_DIR / f"hrpayroll-pre-restore-{stamp}.sqlite3"
    sqlite_copy(DB_PATH, safety)
    fd, temp_name = tempfile.mkstemp(prefix="hrpay-restore-", suffix=".sqlite3", dir=str(DB_PATH.parent))
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        sqlite_copy(source, temp_path)
        os.replace(temp_path, DB_PATH)
        validate_database(DB_PATH)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return safety


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verified HRPAY SQLite backup and restore utility")
    sub = parser.add_subparsers(dest="command")
    backup = sub.add_parser("backup", help="create a consistent verified backup")
    backup.add_argument("--keep", type=int, default=30)
    restore = sub.add_parser("restore", help="restore a verified backup (stop backend first)")
    restore.add_argument("backup_file", type=Path)
    args = parser.parse_args(argv)
    command = args.command or "backup"
    try:
        if command == "backup":
            keep = args.keep if args.command else 30
            if keep < 1:
                raise ValueError("--keep must be at least 1")
            path = create_backup(keep)
            print(f"Backup created: {path}")
        else:
            safety = restore_backup(args.backup_file)
            print(f"Restore completed and verified.\nPre-restore safety backup: {safety}")
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
