"""Unit tests for pure utility functions in slack_handlers.py."""
import time
import pytest
from unittest.mock import MagicMock, patch

import config
import slack_handlers
from slack_handlers import (
    _extract_email,
    _get_history,
    _append_history,
    _handle_register,
    _handle_reminder,
)


@pytest.fixture(autouse=True)
def clear_history():
    slack_handlers._conversation_history.clear()
    yield
    slack_handlers._conversation_history.clear()


# ── _extract_email ────────────────────────────────────────────────────────────

class TestExtractEmail:
    def test_plain_email(self):
        assert _extract_email("user@example.com") == "user@example.com"

    def test_slack_mailto_with_pipe(self):
        assert _extract_email("<mailto:user@example.com|user@example.com>") == "user@example.com"

    def test_slack_mailto_without_pipe(self):
        assert _extract_email("<mailto:user@example.com>") == "user@example.com"

    def test_strips_whitespace(self):
        assert _extract_email("  user@example.com  ") == "user@example.com"

    def test_slack_mailto_strips_whitespace(self):
        assert _extract_email("  <mailto:user@example.com|user@example.com>  ") == "user@example.com"


# ── _append_history / _get_history ───────────────────────────────────────────

class TestConversationHistory:
    def test_append_and_get(self):
        _append_history("U1", "user", "hello")
        history = _get_history("U1")
        assert len(history) == 1
        assert history[0]["role"] == "user"
        assert history[0]["content"] == "hello"

    def test_get_unknown_user_returns_empty(self):
        assert _get_history("U_NOBODY") == []

    def test_append_trims_to_max(self):
        for i in range(config.MAX_HISTORY_MESSAGES + 5):
            _append_history("U2", "user", f"msg {i}")
        assert len(_get_history("U2")) == config.MAX_HISTORY_MESSAGES

    def test_get_history_expired_ttl(self):
        """Messages older than TTL must be cleared and [] returned."""
        slack_handlers._conversation_history["U3"] = [
            {"role": "user", "content": "old", "ts": time.time() - config.HISTORY_TTL_SECONDS - 1}
        ]
        assert _get_history("U3") == []
        assert "U3" not in slack_handlers._conversation_history

    def test_get_history_within_ttl(self):
        slack_handlers._conversation_history["U4"] = [
            {"role": "user", "content": "fresh", "ts": time.time() - 10}
        ]
        result = _get_history("U4")
        assert len(result) == 1
        assert result[0]["content"] == "fresh"

    def test_multiple_users_isolated(self):
        _append_history("UA", "user", "msg-a")
        _append_history("UB", "user", "msg-b")
        assert _get_history("UA")[0]["content"] == "msg-a"
        assert _get_history("UB")[0]["content"] == "msg-b"


# ── _handle_register ─────────────────────────────────────────────────────────

class TestHandleRegister:
    def _say(self):
        return MagicMock()

    def test_valid_id_calls_upsert(self):
        say = self._say()
        with patch("slack_handlers.upsert_user") as mock_upsert:
            _handle_register("register abc-123", "U1", say)
            mock_upsert.assert_called_once_with("U1", "abc-123", "")
        say.assert_called_once()
        assert "abc-123" in say.call_args[0][0]

    def test_valid_id_with_display_name(self):
        say = self._say()
        with patch("slack_handlers.upsert_user") as mock_upsert:
            _handle_register("register abc-123 Alice Bob", "U1", say)
            mock_upsert.assert_called_once_with("U1", "abc-123", "Alice Bob")

    def test_missing_id_shows_usage(self):
        say = self._say()
        with patch("slack_handlers.upsert_user") as mock_upsert:
            _handle_register("register", "U1", say)
            mock_upsert.assert_not_called()
        assert "Usage" in say.call_args[0][0]

    def test_empty_id_shows_usage(self):
        say = self._say()
        with patch("slack_handlers.upsert_user") as mock_upsert:
            _handle_register("register   ", "U1", say)
            mock_upsert.assert_not_called()


# ── _handle_reminder ─────────────────────────────────────────────────────────

class TestHandleReminder:
    def _say(self):
        return MagicMock()

    def _patched(self, user_exists=True):
        """Return context managers: get_user, update_user_reminder, schedule_user_reminder."""
        return (
            patch("slack_handlers.get_user", return_value={"jira_account_id": "J1"} if user_exists else None),
            patch("slack_handlers.update_user_reminder"),
            patch("slack_handlers.schedule_user_reminder"),
        )

    def test_valid_time(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched as mock_sched:
            _handle_reminder("reminder 09:30", "U1", say)
            mock_update.assert_called_once_with("U1", 9, 30)
            mock_sched.assert_called_once_with("U1", 9, 30)
        assert "09:30" in say.call_args[0][0]

    def test_midnight(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 00:00", "U1", say)
            mock_update.assert_called_once_with("U1", 0, 0)

    def test_end_of_day(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 23:59", "U1", say)
            mock_update.assert_called_once_with("U1", 23, 59)

    def test_not_registered(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched(user_exists=False)
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 09:00", "U1", say)
            mock_update.assert_not_called()
        assert "register" in say.call_args[0][0].lower()

    def test_missing_time_arg(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder", "U1", say)
            mock_update.assert_not_called()
        assert "HH:MM" in say.call_args[0][0]

    def test_invalid_format_no_colon(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 0900", "U1", say)
            mock_update.assert_not_called()

    def test_invalid_format_letters(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder ab:cd", "U1", say)
            mock_update.assert_not_called()

    def test_hour_out_of_range(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 25:00", "U1", say)
            mock_update.assert_not_called()
        assert "Invalid" in say.call_args[0][0]

    def test_minute_out_of_range(self):
        say = self._say()
        p_get, p_update, p_sched = self._patched()
        with p_get, p_update as mock_update, p_sched:
            _handle_reminder("reminder 09:60", "U1", say)
            mock_update.assert_not_called()
