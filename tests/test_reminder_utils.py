"""Unit tests for pure formatting functions in reminder.py."""
from datetime import date
import reminder
from reminder import _fmt_hours, _fmt_duration, _format_date


# ── _fmt_hours ────────────────────────────────────────────────────────────────

class TestFmtHours:
    def test_whole_hour(self):
        assert _fmt_hours(1.0) == "1h"

    def test_two_hours(self):
        assert _fmt_hours(2.0) == "2h"

    def test_fractional(self):
        assert _fmt_hours(1.5) == "1.5h"

    def test_less_than_one(self):
        assert _fmt_hours(0.5) == "0.5h"

    def test_zero(self):
        assert _fmt_hours(0.0) == "0h"


# ── _fmt_duration ─────────────────────────────────────────────────────────────

class TestFmtDuration:
    def test_under_one_hour(self):
        assert _fmt_duration(45) == "45m"

    def test_exactly_one_hour(self):
        assert _fmt_duration(60) == "1h"

    def test_exactly_two_hours(self):
        assert _fmt_duration(120) == "2h"

    def test_hours_and_minutes(self):
        assert _fmt_duration(90) == "1h 30m"

    def test_one_minute(self):
        assert _fmt_duration(1) == "1m"

    def test_two_hours_one_minute(self):
        assert _fmt_duration(121) == "2h 1m"


# ── _format_date ──────────────────────────────────────────────────────────────

class TestFormatDate:
    def test_known_thursday(self):
        # March 5, 2026 is a Thursday
        assert _format_date(date(2026, 3, 5)) == "Mar 5 (Thu)"

    def test_january_first(self):
        # Jan 1, 2026 is a Thursday
        assert _format_date(date(2026, 1, 1)) == "Jan 1 (Thu)"

    def test_december(self):
        d = date(2026, 12, 31)
        result = _format_date(d)
        assert result.startswith("Dec 31")

    def test_month_names(self):
        months = [
            (1, "Jan"), (2, "Feb"), (3, "Mar"), (4, "Apr"),
            (5, "May"), (6, "Jun"), (7, "Jul"), (8, "Aug"),
            (9, "Sep"), (10, "Oct"), (11, "Nov"), (12, "Dec"),
        ]
        for month_num, expected_abbr in months:
            result = _format_date(date(2026, month_num, 1))
            assert result.startswith(expected_abbr), f"month {month_num}: got {result!r}"

    def test_day_no_leading_zero(self):
        result = _format_date(date(2026, 3, 5))
        assert "5" in result
        assert "05" not in result
