"""Reminder message building logic — shared between scheduler and agent tool."""

import calendar
import logging
from datetime import datetime, timedelta, date

import requests

import config

logger = logging.getLogger(__name__)

MONTHS_RU = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]
WEEKDAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _tempo_headers():
    return {"Authorization": f"Bearer {config.TEMPO_API_TOKEN}", "Accept": "application/json"}


def _fmt_hours(h: float) -> str:
    return f"{int(h)}ч" if h == int(h) else f"{h}ч"


def _format_date_ru(d: date) -> str:
    return f"{d.day} {MONTHS_RU[d.month - 1]} ({WEEKDAYS_RU[d.weekday()]})"


def _resolve_issue_keys(worklogs: list) -> dict:
    """Fetch issue keys via each worklog's issue.self URL. Returns {issue_id: issue_key}."""
    cache: dict[str, str] = {}
    for w in worklogs:
        issue = w.get("issue", {})
        issue_id = str(issue.get("id", ""))
        self_url = issue.get("self", "")
        if not issue_id or issue_id in cache or not self_url:
            continue
        resp = requests.get(
            self_url,
            auth=(config.JIRA_USERNAME, config.JIRA_API_TOKEN),
            headers={"Accept": "application/json"},
            params={"fields": "key"},
        )
        if resp.ok:
            cache[issue_id] = resp.json().get("key", "")
    return cache


def _get_today_tempo_status(jira_account_id: str, today: date) -> tuple[float, float, list[dict]]:
    """Returns (logged_hours, required_hours, entries) for today."""
    date_str = today.isoformat()
    try:
        schedule_resp = requests.get(
            f"{config.TEMPO_BASE_URL}/user-schedule",
            params={"from": date_str, "to": date_str, "accountId": jira_account_id},
            headers=_tempo_headers(),
        )
        required_seconds = 0
        if schedule_resp.ok:
            required_seconds = sum(
                d.get("requiredSeconds", 0)
                for d in schedule_resp.json().get("results", [])
            )

        worklogs_resp = requests.get(
            f"{config.TEMPO_BASE_URL}/worklogs",
            params={"from": date_str, "to": date_str, "accountId": jira_account_id},
            headers=_tempo_headers(),
        )
        logged_seconds = 0
        entries = []
        if worklogs_resp.ok:
            worklogs = worklogs_resp.json().get("results", [])
            key_map = _resolve_issue_keys(worklogs)
            for w in worklogs:
                issue_id = str(w.get("issue", {}).get("id", ""))
                entries.append({
                    "issue_key": key_map.get(issue_id, w.get("issue", {}).get("key", "?")),
                    "time_spent_seconds": w.get("timeSpentSeconds", 0),
                    "description": w.get("description", ""),
                })
                logged_seconds += w.get("timeSpentSeconds", 0)

        return round(logged_seconds / 3600, 1), round(required_seconds / 3600, 1), entries
    except Exception:
        logger.exception("Failed to get today's Tempo status for %s", jira_account_id)
        return 0.0, 0.0, []


def _get_underlogged_days(jira_account_id: str, today: date) -> list[dict]:
    """Returns underlogged working days before today in the current month."""
    year, mon = today.year, today.month
    last_day_of_month = calendar.monthrange(year, mon)[1]
    date_from = f"{year}-{mon:02d}-01"
    date_to = f"{year}-{mon:02d}-{last_day_of_month:02d}"
    yesterday = (today - timedelta(days=1)).isoformat()

    try:
        schedule_resp = requests.get(
            f"{config.TEMPO_BASE_URL}/user-schedule",
            params={"from": date_from, "to": date_to, "accountId": jira_account_id},
            headers=_tempo_headers(),
        )
        if not schedule_resp.ok:
            return []

        schedule_days = schedule_resp.json().get("results", [])
        working_days = sorted(d["date"] for d in schedule_days if d.get("requiredSeconds", 0) > 0)
        if not working_days:
            return []

        total_required = sum(d.get("requiredSeconds", 0) for d in schedule_days)
        num_days = len(working_days)
        per_day = total_required // num_days
        last_day_seconds = total_required - per_day * (num_days - 1)

        worklogs_resp = requests.get(
            f"{config.TEMPO_BASE_URL}/worklogs",
            params={"from": date_from, "to": yesterday, "accountId": jira_account_id},
            headers=_tempo_headers(),
        )
        logged_by_date: dict[str, int] = {}
        if worklogs_resp.ok:
            for w in worklogs_resp.json().get("results", []):
                d = w.get("startDate", "")
                logged_by_date[d] = logged_by_date.get(d, 0) + w.get("timeSpentSeconds", 0)

        last_working = working_days[-1]
        result = []
        for day_str in working_days:
            if day_str >= today.isoformat():
                break
            expected = last_day_seconds if day_str == last_working else per_day
            logged = logged_by_date.get(day_str, 0)
            if logged < expected:
                d = date.fromisoformat(day_str)
                result.append({
                    "date": d,
                    "logged_h": round(logged / 3600, 1),
                    "expected_h": round(expected / 3600, 1),
                    "missing_h": round((expected - logged) / 3600, 1),
                })
        return result
    except Exception:
        logger.exception("Failed to get underlogged days for %s", jira_account_id)
        return []


def _get_today_calendar_events(google_calendar_id: str, today: date) -> list[dict]:
    """Returns today's non-all-day calendar events with duration."""
    if not config.GOOGLE_SA_KEY_PATH or not google_calendar_id:
        return []
    try:
        from tools import _get_calendar_service
        service = _get_calendar_service()
        if service is None:
            return []
        result = service.events().list(
            calendarId=google_calendar_id,
            timeMin=f"{today.isoformat()}T00:00:00Z",
            timeMax=f"{today.isoformat()}T23:59:59Z",
            singleEvents=True,
            orderBy="startTime",
        ).execute()
        events = []
        for ev in result.get("items", []):
            if "dateTime" not in ev.get("start", {}):
                continue  # skip all-day events
            try:
                s = datetime.fromisoformat(ev["start"]["dateTime"])
                e = datetime.fromisoformat(ev["end"]["dateTime"])
                duration_min = int((e - s).total_seconds() / 60)
            except ValueError:
                continue
            if duration_min <= 0:
                continue
            events.append({"summary": ev.get("summary", "(без названия)"), "duration_min": duration_min})
        return events
    except Exception:
        logger.exception("Failed to get calendar events for %s", google_calendar_id)
        return []


def _fmt_duration(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} мин"
    h, m = divmod(minutes, 60)
    return f"{h}ч {m}мин" if m else f"{h}ч"


def build_reminder_message(jira_account_id: str, google_calendar_id: str) -> tuple[str, list]:
    """Build Slack reminder. Returns (fallback_text, blocks)."""
    today = datetime.now().date()
    blocks: list[dict] = []

    blocks.append({
        "type": "header",
        "text": {"type": "plain_text", "text": "⏰ Напоминание о логировании", "emoji": True},
    })

    # ── Today's status ───────────────────────────────────────────────────────
    if config.TEMPO_API_TOKEN and jira_account_id:
        logged_h, required_h, entries = _get_today_tempo_status(jira_account_id, today)
        remaining_h = max(round(required_h - logged_h, 1), 0)

        if required_h > 0:
            today_line = (
                f"*Сегодня:* залоговано {_fmt_hours(logged_h)} из {_fmt_hours(required_h)}"
            )
            if remaining_h > 0:
                today_line += f" — осталось *{_fmt_hours(remaining_h)}*"
            else:
                today_line += " ✅"
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": today_line}})

        if entries:
            lines = "\n".join(
                f"• {e['issue_key']} — {_fmt_hours(round(e['time_spent_seconds'] / 3600, 1))}"
                + (f" — {e['description']}" if e.get("description") else "")
                for e in entries
            )
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"_Залоговано сегодня:_\n{lines}"},
            })

        # ── Previous debts ───────────────────────────────────────────────────
        debts = _get_underlogged_days(jira_account_id, today)
        if debts:
            lines = "\n".join(
                f"• {_format_date_ru(d['date'])} — {_fmt_hours(d['logged_h'])} из "
                f"{_fmt_hours(d['expected_h'])} (долг {_fmt_hours(d['missing_h'])})"
                for d in debts
            )
            blocks.append({"type": "divider"})
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"📋 *Долги за прошлые дни:*\n{lines}"},
            })

    # ── Calendar events ──────────────────────────────────────────────────────
    if google_calendar_id:
        events = _get_today_calendar_events(google_calendar_id, today)
        if events:
            lines = "\n".join(
                f"• {ev['summary']} — {_fmt_duration(ev['duration_min'])}"
                for ev in events
            )
            blocks.append({"type": "divider"})
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "📅 *Сегодня были встречи:*\n" + lines,
                },
            })

    blocks.append({"type": "divider"})
    blocks.append({
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": "Напишите мне что логировать, например:\n> `2ч на PROJ-123 фикс бага, 1ч код ревью`",
        },
    })

    return "⏰ Не забудь залогировать время!", blocks
