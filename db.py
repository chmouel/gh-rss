"""SQLite database for state management."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


MAX_SEEN_IDS = 500


def format_timestamp(value: datetime) -> str:
    """Format datetime to GitHub timestamp string."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(value: str) -> datetime:
    """Parse GitHub timestamp string to datetime.

    Handles both 'Z' suffix and '+00:00' format for compatibility.
    """
    # Replace Z suffix with +00:00 for fromisoformat compatibility (Python <3.11)
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def init_db(db_path: Path) -> sqlite3.Connection:
    """Initialize database and return connection."""
    if db_path.exists():
        if db_path.is_dir():
            raise RuntimeError(f"database path is a directory: {db_path}")
        if db_path.stat().st_size > 0:
            with db_path.open("rb") as handle:
                header = handle.read(16)
            if not header.startswith(b"SQLite format 3\0"):
                stripped = header.lstrip()
                if stripped.startswith((b"{", b"[")):
                    raise RuntimeError(
                        "state file appears to be JSON from older versions; "
                        f"move or delete it before using SQLite: {db_path}"
                    )
                raise RuntimeError(f"state file is not a SQLite database: {db_path}")
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Create schema
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS repo_type_state (
                repo TEXT NOT NULL,
                type_key TEXT NOT NULL,
                last_seen TEXT,
                PRIMARY KEY (repo, type_key)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS seen_events (
                repo TEXT NOT NULL,
                type_key TEXT NOT NULL,
                event_id TEXT NOT NULL,
                seen_at TEXT NOT NULL,
                PRIMARY KEY (repo, type_key, event_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_seen_events_repo_type_seen
            ON seen_events (repo, type_key, seen_at DESC)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS owner_cache (
                owner TEXT PRIMARY KEY,
                owner_type TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS owner_repos (
                owner TEXT NOT NULL,
                repo TEXT NOT NULL,
                PRIMARY KEY (owner, repo),
                FOREIGN KEY (owner) REFERENCES owner_cache(owner) ON DELETE CASCADE
            )
        """)

        conn.commit()
        return conn
    except sqlite3.Error as e:
        raise RuntimeError(f"Failed to initialize database at {db_path}: {e}")


def get_seen_ids(conn: sqlite3.Connection, repo: str, type_key: str) -> list[str]:
    """Get list of seen event IDs for a repo/type."""
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT event_id FROM seen_events
            WHERE repo = ? AND type_key = ?
            ORDER BY seen_at DESC, event_id DESC
            LIMIT ?
            """,
            (repo, type_key, MAX_SEEN_IDS),
        )
        return [row["event_id"] for row in cursor.fetchall()]
    except sqlite3.Error as e:
        raise RuntimeError(f"Failed to get seen IDs for {repo}/{type_key}: {e}")


def get_last_seen(conn: sqlite3.Connection, repo: str, type_key: str) -> str | None:
    """Get last_seen timestamp for a repo/type."""
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT last_seen FROM repo_type_state
            WHERE repo = ? AND type_key = ?
            """,
            (repo, type_key),
        )
        row = cursor.fetchone()
        return row["last_seen"] if row else None
    except sqlite3.Error as e:
        raise RuntimeError(f"Failed to get last_seen for {repo}/{type_key}: {e}")


def update_seen_events(
    conn: sqlite3.Connection,
    repo: str,
    type_key: str,
    event_entries: list[tuple[str, str]],
    last_seen: str | None,
) -> None:
    """Update seen events and last_seen timestamp for a repo/type.

    If last_seen is None, the existing value is preserved to avoid resetting
    the cutoff when no new events are found.
    """
    try:
        cursor = conn.cursor()

        # Ensure repo_type_state entry exists and update last_seen only if provided
        if last_seen is not None:
            cursor.execute(
                """
                INSERT INTO repo_type_state (repo, type_key, last_seen)
                VALUES (?, ?, ?)
                ON CONFLICT (repo, type_key) DO UPDATE SET last_seen = ?
                """,
                (repo, type_key, last_seen, last_seen),
            )
        else:
            # Only create entry if it doesn't exist, preserve existing last_seen
            cursor.execute(
                """
                INSERT OR IGNORE INTO repo_type_state (repo, type_key, last_seen)
                VALUES (?, ?, NULL)
                """,
                (repo, type_key),
            )

        # Add new event IDs with event timestamps
        for event_id, event_seen_at in event_entries:
            cursor.execute(
                """
                INSERT OR IGNORE INTO seen_events (repo, type_key, event_id, seen_at)
                VALUES (?, ?, ?, ?)
                """,
                (repo, type_key, event_id, event_seen_at),
            )

        # Trim old events (keep only MAX_SEEN_IDS most recent)
        # Use NOT IN subquery instead of LIMIT -1 for clarity
        cursor.execute(
            """
            DELETE FROM seen_events
            WHERE repo = ? AND type_key = ?
            AND event_id NOT IN (
                SELECT event_id FROM seen_events
                WHERE repo = ? AND type_key = ?
                ORDER BY seen_at DESC, event_id DESC
                LIMIT ?
            )
            """,
            (repo, type_key, repo, type_key, MAX_SEEN_IDS),
        )

        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        raise RuntimeError(f"Failed to update seen events for {repo}/{type_key}: {e}")


def get_cached_owner_repos(
    conn: sqlite3.Connection, owner: str, cache_days: int
) -> list[str] | None:
    """Get cached repo list for owner if not stale."""
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT fetched_at FROM owner_cache
            WHERE owner = ?
            """,
            (owner,),
        )
        row = cursor.fetchone()
        if not row:
            return None

        fetched_at = parse_timestamp(row["fetched_at"])
        if datetime.now().astimezone() - fetched_at > timedelta(days=cache_days):
            return None

        cursor.execute(
            """
            SELECT repo FROM owner_repos
            WHERE owner = ?
            ORDER BY repo
            """,
            (owner,),
        )
        return [row["repo"] for row in cursor.fetchall()]
    except (sqlite3.Error, ValueError) as e:
        raise RuntimeError(f"Failed to get cached repos for {owner}: {e}")


def get_cached_owner_type(conn: sqlite3.Connection, owner: str) -> str | None:
    """Get cached owner type."""
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT owner_type FROM owner_cache
            WHERE owner = ?
            """,
            (owner,),
        )
        row = cursor.fetchone()
        return row["owner_type"] if row else None
    except sqlite3.Error as e:
        raise RuntimeError(f"Failed to get cached owner type for {owner}: {e}")


def update_owner_cache(
    conn: sqlite3.Connection,
    owner: str,
    owner_type: str,
    repos: list[str],
) -> None:
    """Update owner cache with repo list and metadata."""
    try:
        cursor = conn.cursor()
        now = format_timestamp(datetime.now().astimezone())

        # Update or insert owner metadata
        cursor.execute(
            """
            INSERT INTO owner_cache (owner, owner_type, fetched_at)
            VALUES (?, ?, ?)
            ON CONFLICT (owner) DO UPDATE SET
                owner_type = ?,
                fetched_at = ?
            """,
            (owner, owner_type, now, owner_type, now),
        )

        # Clear old repos and insert new ones
        cursor.execute("DELETE FROM owner_repos WHERE owner = ?", (owner,))
        for repo in repos:
            cursor.execute(
                """
                INSERT INTO owner_repos (owner, repo)
                VALUES (?, ?)
                """,
                (owner, repo),
            )

        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        raise RuntimeError(f"Failed to update owner cache for {owner}: {e}")


def remove_repo(conn: sqlite3.Connection, repo: str) -> None:
    """Remove all state related to a repository.

    This deletes rows from repo_type_state, seen_events, and owner_repos.
    It intentionally does not remove owner_cache entries so that owner-level
    metadata remains available for other repos.
    """
    try:
        cursor = conn.cursor()
        # Use a transaction to ensure atomic removal
        cursor.execute("BEGIN")
        cursor.execute("DELETE FROM repo_type_state WHERE repo = ?", (repo,))
        cursor.execute("DELETE FROM seen_events WHERE repo = ?", (repo,))
        cursor.execute("DELETE FROM owner_repos WHERE repo = ?", (repo,))
        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        raise RuntimeError(f"Failed to remove repo {repo} from state DB: {e}")
