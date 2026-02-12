#!/usr/bin/env -S uv --quiet run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Import legacy JSON state into SQLite."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import db


DEFAULT_JSON = "/home/chmouel/Sync/misc/github-activity-rss.state.json"
DEFAULT_DB = "/tmp/github-activity-rss.state.db"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Import legacy JSON state into a SQLite database."
    )
    parser.add_argument("--json-path", default=DEFAULT_JSON)
    parser.add_argument("--db-path", default=DEFAULT_DB)
    return parser.parse_args()


def load_state(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise RuntimeError(f"JSON file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {path}: {exc}") from exc


def seen_at_for(last_seen: str | None) -> str:
    if last_seen:
        return last_seen
    return db.format_timestamp(datetime.now(timezone.utc))


def import_owner_cache(cursor, owners: dict) -> None:
    for owner, info in owners.items():
        owner_type = info.get("owner_type")
        fetched_at = info.get("fetched_at")
        if not owner_type or not fetched_at:
            continue
        cursor.execute(
            """
            INSERT INTO owner_cache (owner, owner_type, fetched_at)
            VALUES (?, ?, ?)
            ON CONFLICT (owner) DO UPDATE SET
                owner_type = excluded.owner_type,
                fetched_at = excluded.fetched_at
            """,
            (owner, owner_type, fetched_at),
        )
        repos = info.get("repos", [])
        cursor.execute("DELETE FROM owner_repos WHERE owner = ?", (owner,))
        for repo in repos:
            cursor.execute(
                "INSERT OR IGNORE INTO owner_repos (owner, repo) VALUES (?, ?)",
                (owner, repo),
            )


def import_repo_state(cursor, repos: dict) -> None:
    for repo, repo_info in repos.items():
        types = repo_info.get("types", {})
        for type_key, info in types.items():
            last_seen = info.get("last_seen")
            cursor.execute(
                """
                INSERT INTO repo_type_state (repo, type_key, last_seen)
                VALUES (?, ?, ?)
                ON CONFLICT (repo, type_key) DO UPDATE SET last_seen = excluded.last_seen
                """,
                (repo, type_key, last_seen),
            )
            seen_at = seen_at_for(last_seen)
            for event_id in info.get("seen_ids", []):
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO seen_events
                        (repo, type_key, event_id, seen_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (repo, type_key, str(event_id), seen_at),
                )


def main() -> int:
    args = parse_args()
    json_path = Path(args.json_path).expanduser()
    db_path = Path(args.db_path).expanduser()
    state = load_state(json_path)
    conn = db.init_db(db_path)
    try:
        cursor = conn.cursor()
        import_owner_cache(cursor, state.get("owners", {}))
        import_repo_state(cursor, state.get("repos", {}))
        conn.commit()
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
