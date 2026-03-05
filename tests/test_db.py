"""Unit tests for db.py — all run against a temp SQLite file."""
import pytest
import db


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()


# ── init_db ──────────────────────────────────────────────────────────────────

def test_init_db_idempotent():
    """Calling init_db twice must not raise (migration guard)."""
    db.init_db()


# ── get_user ─────────────────────────────────────────────────────────────────

def test_get_user_missing_returns_none():
    assert db.get_user("U_NOBODY") is None


# ── upsert_user ──────────────────────────────────────────────────────────────

def test_upsert_then_get():
    db.upsert_user("U1", "jira-123", "Alice", "Europe/Moscow")
    user = db.get_user("U1")
    assert user["jira_account_id"] == "jira-123"
    assert user["jira_display_name"] == "Alice"
    assert user["timezone"] == "Europe/Moscow"


def test_upsert_updates_existing():
    db.upsert_user("U1", "jira-old", "Old Name")
    db.upsert_user("U1", "jira-new", "New Name")
    user = db.get_user("U1")
    assert user["jira_account_id"] == "jira-new"
    assert user["jira_display_name"] == "New Name"


def test_upsert_default_timezone():
    db.upsert_user("U2", "jira-456")
    assert db.get_user("U2")["timezone"] == "UTC"


def test_upsert_does_not_reset_reminder():
    """Re-upserting a user must not overwrite reminder set separately."""
    db.upsert_user("U3", "jira-789")
    db.update_user_reminder("U3", 9, 30)
    db.upsert_user("U3", "jira-789", "Same")
    user = db.get_user("U3")
    # reminder_hour/minute should still be set (not reset by upsert)
    assert user["reminder_hour"] == 9
    assert user["reminder_minute"] == 30


# ── update_user_reminder ─────────────────────────────────────────────────────

def test_update_user_reminder():
    db.upsert_user("U4", "jira-r")
    db.update_user_reminder("U4", 17, 45)
    user = db.get_user("U4")
    assert user["reminder_hour"] == 17
    assert user["reminder_minute"] == 45


def test_update_user_reminder_midnight():
    db.upsert_user("U5", "jira-m")
    db.update_user_reminder("U5", 0, 0)
    user = db.get_user("U5")
    assert user["reminder_hour"] == 0
    assert user["reminder_minute"] == 0


# ── update_user_calendar ─────────────────────────────────────────────────────

def test_update_user_calendar():
    db.upsert_user("U6", "jira-c")
    db.update_user_calendar("U6", "alice@gmail.com")
    assert db.get_user("U6")["google_calendar_id"] == "alice@gmail.com"


def test_update_user_calendar_clear():
    db.upsert_user("U7", "jira-c2")
    db.update_user_calendar("U7", "alice@gmail.com")
    db.update_user_calendar("U7", "")
    assert db.get_user("U7")["google_calendar_id"] == ""


# ── delete_user ──────────────────────────────────────────────────────────────

def test_delete_user():
    db.upsert_user("U8", "jira-del")
    db.delete_user("U8")
    assert db.get_user("U8") is None


def test_delete_nonexistent_user_does_not_raise():
    db.delete_user("U_GHOST")


# ── get_all_users ────────────────────────────────────────────────────────────

def test_get_all_users_empty():
    assert db.get_all_users() == []


def test_get_all_users_returns_all():
    db.upsert_user("UA", "jira-a")
    db.upsert_user("UB", "jira-b")
    ids = {u["slack_user_id"] for u in db.get_all_users()}
    assert ids == {"UA", "UB"}
