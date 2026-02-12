# Tests for db.remove_repo
import sqlite3
from pathlib import Path

import db


def setup_in_memory_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # Initialize schema using existing function logic by creating tables
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE repo_type_state (
            repo TEXT NOT NULL,
            type_key TEXT NOT NULL,
            last_seen TEXT,
            PRIMARY KEY (repo, type_key)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE seen_events (
            repo TEXT NOT NULL,
            type_key TEXT NOT NULL,
            event_id TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (repo, type_key, event_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE owner_repos (
            owner TEXT NOT NULL,
            repo TEXT NOT NULL,
            PRIMARY KEY (owner, repo)
        )
        """
    )
    conn.commit()
    return conn


def test_remove_repo_deletes_rows():
    conn = setup_in_memory_db()
    cursor = conn.cursor()
    # Insert sample rows
    cursor.execute(
        "INSERT INTO repo_type_state (repo, type_key, last_seen) VALUES (?, ?, ?)",
        ("owner/repo", "pushes", "2020-01-01T00:00:00Z"),
    )
    cursor.execute(
        "INSERT INTO seen_events (repo, type_key, event_id, seen_at) VALUES (?, ?, ?, ?)",
        ("owner/repo", "pushes", "evt1", "2020-01-01T00:00:00Z"),
    )
    cursor.execute(
        "INSERT INTO owner_repos (owner, repo) VALUES (?, ?)", ("owner", "owner/repo")
    )
    conn.commit()

    # Remove repo
    db.remove_repo(conn, "owner/repo")

    # Assert rows removed
    cursor.execute(
        "SELECT COUNT(*) as cnt FROM repo_type_state WHERE repo = ?", ("owner/repo",)
    )
    assert cursor.fetchone()["cnt"] == 0
    cursor.execute(
        "SELECT COUNT(*) as cnt FROM seen_events WHERE repo = ?", ("owner/repo",)
    )
    assert cursor.fetchone()["cnt"] == 0
    cursor.execute(
        "SELECT COUNT(*) as cnt FROM owner_repos WHERE repo = ?", ("owner/repo",)
    )
    assert cursor.fetchone()["cnt"] == 0


def test_remove_repo_noop_on_missing():
    conn = setup_in_memory_db()
    # Should not raise
    db.remove_repo(conn, "does/not-exist")
