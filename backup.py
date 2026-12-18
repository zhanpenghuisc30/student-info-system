import argparse
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from flask import Flask


def validate_school_snapshot(db):
    required = {"users", "students", "classrooms"}
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not required <= present:
        raise ValueError("The snapshot does not contain the school database tables.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("The snapshot contains a broken foreign key.")


def backup_database(source, dest, *, verify_school=False):
    source = Path(source).resolve()
    destination = Path(dest).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    with TemporaryDirectory(prefix=".backup-", dir=destination.parent) as directory:
        temporary = Path(directory) / "snapshot.sqlite3"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(temporary)) as target:
                src.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup integrity check failed.")
                if verify_school:
                    validate_school_snapshot(target)
        # Publish the complete snapshot atomically, keeping any existing file.
        if os.name == "nt":
            temporary.rename(destination)
        else:
            os.link(temporary, destination)
    return destination


def backup_if_due(source):
    source = Path(source)
    path = source.parent / "backups" / f"daily-{datetime.now():%Y%m%d}.sqlite3"
    try:
        return backup_database(source, path)
    except FileExistsError:
        return None


def restore_snapshot(source, destination):
    return backup_database(source, destination, verify_school=True)


def main():
    instance = Path(Flask("app").instance_path)
    parser = argparse.ArgumentParser(description="Create a checked backup or restore to a new database file.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--source", type=Path, help="Database to back up. Defaults to the local school database.")
    source.add_argument("--restore", type=Path, metavar="SNAPSHOT", help="Verify and restore a snapshot to a new file.")
    parser.add_argument("--output", type=Path, metavar="NEW_FILE")
    args = parser.parse_args()
    if args.restore and args.output is None:
        parser.error("--restore requires --output with a new file path")
    try:
        if args.restore:
            restored = restore_snapshot(args.restore, args.output)
            print(f"Restored and verified: {restored}")
        else:
            default_target = instance / "backups" / f"school-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
            print(f"Backup: {backup_database(args.source or instance / 'school.sqlite3', args.output or default_target)}")
    except (OSError, ValueError, sqlite3.DatabaseError, RuntimeError) as error:
        parser.exit(1, f"Backup or restore failed: {error}\n")


if __name__ == "__main__":
    main()

