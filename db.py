"""SQLite database for user mapping (slack_id -> jira_account_id)."""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "jibot.db")


def _get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = _get_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            slack_user_id TEXT PRIMARY KEY,
            jira_account_id TEXT NOT NULL,
            jira_display_name TEXT DEFAULT '',
            timezone TEXT DEFAULT 'UTC',
            reminder_hour INTEGER DEFAULT NULL,
            reminder_minute INTEGER DEFAULT NULL
        )
        """
    )
    # Migration for existing DBs
    for col, default in [("reminder_hour", "9"), ("reminder_minute", "0")]:
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER DEFAULT {default}")
        except sqlite3.OperationalError:
            pass  # column already exists
    try:
        conn.execute("ALTER TABLE users ADD COLUMN google_calendar_id TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # column already exists
    conn.commit()
    conn.close()


def get_user(slack_user_id: str) -> dict | None:
    conn = _get_conn()
    row = conn.execute(
        "SELECT * FROM users WHERE slack_user_id = ?", (slack_user_id,)
    ).fetchone()
    conn.close()
    if row:
        return dict(row)
    return None


def upsert_user(slack_user_id: str, jira_account_id: str, jira_display_name: str = "", timezone: str = "UTC"):
    conn = _get_conn()
    conn.execute(
        """
        INSERT INTO users (slack_user_id, jira_account_id, jira_display_name, timezone, reminder_hour, reminder_minute)
        VALUES (?, ?, ?, ?, NULL, NULL)
        ON CONFLICT(slack_user_id) DO UPDATE SET
            jira_account_id = excluded.jira_account_id,
            jira_display_name = excluded.jira_display_name,
            timezone = excluded.timezone
        """,
        (slack_user_id, jira_account_id, jira_display_name, timezone),
    )
    conn.commit()
    conn.close()


def update_user_reminder(slack_user_id: str, hour: int, minute: int):
    conn = _get_conn()
    conn.execute(
        "UPDATE users SET reminder_hour = ?, reminder_minute = ? WHERE slack_user_id = ?",
        (hour, minute, slack_user_id),
    )
    conn.commit()
    conn.close()


def get_all_users() -> list[dict]:
    conn = _get_conn()
    rows = conn.execute("SELECT * FROM users").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_user_calendar(slack_user_id: str, google_calendar_id: str):
    conn = _get_conn()
    conn.execute(
        "UPDATE users SET google_calendar_id = ? WHERE slack_user_id = ?",
        (google_calendar_id, slack_user_id),
    )
    conn.commit()
    conn.close()


def delete_user(slack_user_id: str):
    conn = _get_conn()
    conn.execute("DELETE FROM users WHERE slack_user_id = ?", (slack_user_id,))
    conn.commit()
    conn.close()
