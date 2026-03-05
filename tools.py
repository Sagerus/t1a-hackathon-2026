"""Custom MCP tools for Jibot: worklog logging, Slack messaging, confirmation, calendar."""

import json
import os
import requests
import calendar
from datetime import datetime, timedelta

from claude_agent_sdk import tool, create_sdk_mcp_server
import config

# ── Jira worklog ────────────────────────────────────────────────────────────

@tool(
    "log_jira_worklog",
    "Log a worklog entry to a Jira issue. Returns the created worklog or error.",
    {"issue_key": str, "time_spent_seconds": int, "comment": str, "jira_account_id": str, "date": str},
)
async def log_jira_worklog(args):
    issue_key = args["issue_key"]
    time_spent_seconds = args["time_spent_seconds"]
    comment = args.get("comment", "")
    jira_account_id = args.get("jira_account_id", "")
    date = args.get("date", "")  # YYYY-MM-DD, defaults to today

    url = f"{config.JIRA_URL}/rest/api/3/issue/{issue_key}/worklog"
    payload = {
        "timeSpentSeconds": time_spent_seconds,
        "comment": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": f"{comment} (logged by Jibot)" if comment else "Logged by Jibot"}],
                }
            ],
        },
    }
    if date:
        try:
            started_dt = datetime.strptime(date, "%Y-%m-%d")
            payload["started"] = started_dt.strftime("%Y-%m-%dT00:00:00.000+0000")
        except ValueError:
            pass
    if jira_account_id:
        payload["author"] = {"accountId": jira_account_id}

    resp = requests.post(
        url,
        json=payload,
        auth=(config.JIRA_USERNAME, config.JIRA_API_TOKEN),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )

    if resp.ok:
        data = resp.json()
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "success": True,
                            "issue_key": issue_key,
                            "worklog_id": data.get("id"),
                            "time_spent": data.get("timeSpent"),
                        }
                    ),
                }
            ]
        }
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {"success": False, "status": resp.status_code, "error": resp.text[:500]}
                ),
            }
        ]
    }


# ── Slack messaging ─────────────────────────────────────────────────────────

# We store a reference to the Slack client, set at startup from app.py
_slack_client = None
_current_channel = None


def set_slack_client(client):
    global _slack_client
    _slack_client = client


def set_current_channel(channel: str):
    global _current_channel
    _current_channel = channel


@tool(
    "send_slack_message",
    "Send a message to a Slack user via DM. Supports Block Kit blocks (JSON array) or plain text.",
    {"slack_user_id": str, "text": str, "blocks": str, "channel_id": str},
)
async def send_slack_message(args):
    slack_user_id = args["slack_user_id"]
    text = args.get("text", "")
    blocks_raw = args.get("blocks", "")
    channel_id = args.get("channel_id", "")

    if _slack_client is None:
        return {"content": [{"type": "text", "text": '{"error": "Slack client not initialized"}'}]}

    blocks = None
    if blocks_raw:
        try:
            blocks = json.loads(blocks_raw)
        except json.JSONDecodeError:
            blocks = None

    # Use channel_id from context to avoid reopening/creating new conversations
    if channel_id:
        channel = channel_id
    else:
        conv = _slack_client.conversations_open(users=[slack_user_id])
        channel = conv["channel"]["id"]

    kwargs = {"channel": channel, "text": text}
    if blocks:
        kwargs["blocks"] = blocks

    result = _slack_client.chat_postMessage(**kwargs)

    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"success": result["ok"], "ts": result.get("ts")}),
            }
        ]
    }


# ── Confirmation tool ───────────────────────────────────────────────────────

@tool(
    "confirm_time_entries",
    (
        "Present parsed time entries to the user for confirmation via Slack interactive message. "
        "entries_json is a JSON array of objects with keys: issue_key, summary, duration_seconds, comment, date (optional YYYY-MM-DD)."
    ),
    {"slack_user_id": str, "entries_json": str, "channel_id": str},
)
async def confirm_time_entries(args):
    slack_user_id = args["slack_user_id"]
    entries = json.loads(args["entries_json"])
    channel_id = args.get("channel_id", "")

    if _slack_client is None:
        return {"content": [{"type": "text", "text": '{"error": "Slack client not initialized"}'}]}

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Time Log Confirmation", "emoji": True},
        }
    ]

    for i, entry in enumerate(entries):
        hours = entry["duration_seconds"] / 3600
        date_str = f" | 📅 {entry['date']}" if entry.get("date") else ""
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*{entry['issue_key']}* — {entry.get('summary', '')}\n"
                        f"Duration: *{hours:.1f}h* | {entry.get('comment', '')}{date_str}"
                    ),
                },
            }
        )
        blocks.append({"type": "divider"})

    blocks.append(
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Confirm"},
                    "style": "primary",
                    "action_id": "confirm_log",
                    "value": json.dumps(entries),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Cancel"},
                    "style": "danger",
                    "action_id": "cancel_log",
                },
            ],
        }
    )

    # Use channel_id from context to avoid reopening/creating new conversations
    if channel_id:
        channel = channel_id
    else:
        conv = _slack_client.conversations_open(users=[slack_user_id])
        channel = conv["channel"]["id"]

    result = _slack_client.chat_postMessage(
        channel=channel, text="Please confirm your time entries:", blocks=blocks
    )

    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"success": result["ok"], "awaiting_confirmation": True}),
            }
        ]
    }


# ── Google Calendar ─────────────────────────────────────────────────────────

def _get_calendar_service():
    """Build a Google Calendar API service using service account credentials."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    key_path = config.GOOGLE_SA_KEY_PATH
    if not key_path or not os.path.exists(key_path):
        return None

    credentials = service_account.Credentials.from_service_account_file(
        key_path, scopes=["https://www.googleapis.com/auth/calendar.readonly"]
    )
    return build("calendar", "v3", credentials=credentials)


@tool(
    "get_calendar_events",
    (
        "Fetch Google Calendar events for a user on a given date range. "
        "Returns event summaries, start/end times, and durations. "
        "The user must have shared their calendar with the service account email."
    ),
    {"google_calendar_id": str, "date": str, "days": int},
)
async def get_calendar_events(args):
    calendar_id = args["google_calendar_id"]
    date_str = args.get("date", datetime.now().strftime("%Y-%m-%d"))
    days = args.get("days", 1)

    if not config.GOOGLE_SA_KEY_PATH:
        return {
            "content": [{"type": "text", "text": json.dumps({
                "error": "Google Calendar is not configured on the server. An administrator needs to set GOOGLE_SA_KEY_PATH in the environment."
            })}]
        }

    service = _get_calendar_service()
    if service is None:
        return {
            "content": [{"type": "text", "text": json.dumps({
                "error": "Google Calendar service account key file not found at the configured path. Please contact the server administrator."
            })}]
        }

    try:
        start_dt = datetime.fromisoformat(date_str.split("T")[0])
    except ValueError:
        return {
            "content": [{"type": "text", "text": json.dumps({
                "error": f"Invalid date format: {date_str}. Use YYYY-MM-DD."
            })}]
        }

    time_min = start_dt.strftime("%Y-%m-%dT00:00:00Z")
    time_max = (start_dt + timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")

    try:
        events_result = service.events().list(
            calendarId=calendar_id,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            orderBy="startTime",
        ).execute()
    except Exception as e:
        return {
            "content": [{"type": "text", "text": json.dumps({
                "error": f"Google Calendar API error: {str(e)}"
            })}]
        }

    events = events_result.get("items", [])
    parsed = []
    for ev in events:
        start = ev["start"].get("dateTime", ev["start"].get("date", ""))
        end = ev["end"].get("dateTime", ev["end"].get("date", ""))

        duration_seconds = 0
        if "dateTime" in ev["start"] and "dateTime" in ev["end"]:
            try:
                s = datetime.fromisoformat(start)
                e = datetime.fromisoformat(end)
                duration_seconds = int((e - s).total_seconds())
            except ValueError:
                pass

        parsed.append({
            "summary": ev.get("summary", "(no title)"),
            "start": start,
            "end": end,
            "duration_seconds": duration_seconds,
            "description": ev.get("description", ""),
        })

    return {
        "content": [{"type": "text", "text": json.dumps({
            "success": True,
            "date": date_str,
            "days": days,
            "event_count": len(parsed),
            "events": parsed,
        })}]
    }


# ── Tempo ────────────────────────────────────────────────────────────────────

def _no_token():
    return {"content": [{"type": "text", "text": json.dumps({"success": False, "error": "TEMPO_API_TOKEN is not configured"})}]}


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


# ── Get worklogs for a specific date ────────────────────────────────────────
_HEADERS = lambda: {
    "Authorization": f"Bearer {config.TEMPO_API_TOKEN}",
    "Accept": "application/json",
}


@tool(
    "get_tempo_worklogs",
    "Fetch logged worklogs from Tempo Timesheets for a specific date. Returns entries with issue key, time spent, and description.",
    {"date": str, "jira_account_id": str},
)
async def get_tempo_worklogs(args):
    """date: YYYY-MM-DD"""
    if not config.TEMPO_API_TOKEN:
        return _no_token()

    date = args["date"]
    jira_account_id = args["jira_account_id"]

    resp = requests.get(
        f"{config.TEMPO_BASE_URL}/worklogs",
        params={"from": date, "to": date, "accountId": jira_account_id},
        headers=_HEADERS(),
    )
    if not resp.ok:
        return {"content": [{"type": "text", "text": json.dumps({"success": False, "status": resp.status_code, "error": resp.text[:500]})}]}

    worklogs = resp.json().get("results", [])
    key_map = _resolve_issue_keys(worklogs)
    entries = [
        {
            "issue_key": key_map.get(str(w.get("issue", {}).get("id", "")), w.get("issue", {}).get("key", "")),
            "time_spent_seconds": w.get("timeSpentSeconds", 0),
            "description": w.get("description", ""),
            "start_date": w.get("startDate", date),
        }
        for w in worklogs
    ]
    total_seconds = sum(e["time_spent_seconds"] for e in entries)

    return {"content": [{"type": "text", "text": json.dumps({
        "success": True,
        "date": date,
        "total_seconds": total_seconds,
        "total_hours": round(total_seconds / 3600, 2),
        "entries": entries,
    })}]}


# ── Get monthly summary ──────────────────────────────────────────────────────

@tool(
    "get_tempo_monthly_summary",
    "Fetch monthly time data from Tempo Timesheets: logged hours, required hours, remaining hours, and per-entry details. month format: YYYY-MM.",
    {"month": str, "jira_account_id": str},
)
async def get_tempo_monthly_summary(args):
    """month: YYYY-MM"""
    if not config.TEMPO_API_TOKEN:
        return _no_token()

    month = args["month"]
    jira_account_id = args["jira_account_id"]

    try:
        year, mon = int(month[:4]), int(month[5:7])
    except (ValueError, IndexError):
        return {"content": [{"type": "text", "text": json.dumps({"success": False, "error": "month must be YYYY-MM"})}]}

    last_day = calendar.monthrange(year, mon)[1]
    date_from = f"{year}-{mon:02d}-01"
    date_to = f"{year}-{mon:02d}-{last_day:02d}"

    worklogs_resp = requests.get(
        f"{config.TEMPO_BASE_URL}/worklogs",
        params={"from": date_from, "to": date_to, "accountId": jira_account_id},
        headers=_HEADERS(),
    )
    if not worklogs_resp.ok:
        return {"content": [{"type": "text", "text": json.dumps({"success": False, "status": worklogs_resp.status_code, "error": worklogs_resp.text[:500]})}]}

    worklogs = worklogs_resp.json().get("results", [])
    key_map = _resolve_issue_keys(worklogs)
    entries = [
        {
            "issue_key": key_map.get(str(w.get("issue", {}).get("id", "")), w.get("issue", {}).get("key", "")),
            "time_spent_seconds": w.get("timeSpentSeconds", 0),
            "description": w.get("description", ""),
            "start_date": w.get("startDate", ""),
        }
        for w in worklogs
    ]
    logged_seconds = sum(e["time_spent_seconds"] for e in entries)

    schedule_resp = requests.get(
        f"{config.TEMPO_BASE_URL}/user-schedule",
        params={"from": date_from, "to": date_to, "accountId": jira_account_id},
        headers=_HEADERS(),
    )
    required_seconds = 0
    if schedule_resp.ok:
        required_seconds = sum(
            day.get("requiredSeconds", 0)
            for day in schedule_resp.json().get("results", [])
        )

    logged_h = round(logged_seconds / 3600, 1)
    required_h = round(required_seconds / 3600, 1)

    return {"content": [{"type": "text", "text": json.dumps({
        "success": True,
        "month": month,
        "logged_hours": logged_h,
        "required_hours": required_h,
        "remaining_hours": round(max(required_h - logged_h, 0), 1),
        "entries": entries,
    })}]}


# ── Get underlogged days ─────────────────────────────────────────────────────

@tool(
    "get_tempo_underlogged_days",
    (
        "Find specific past working days in a month where the user logged fewer hours than required. "
        "Divides monthly required hours equally across working days (last day gets the remainder if not divisible). "
        "Returns only days that have already passed and are underlogged. month format: YYYY-MM."
    ),
    {"month": str, "jira_account_id": str},
)
async def get_tempo_underlogged_days(args):
    """month: YYYY-MM"""
    if not config.TEMPO_API_TOKEN:
        return _no_token()

    month = args["month"]
    jira_account_id = args["jira_account_id"]

    try:
        year, mon = int(month[:4]), int(month[5:7])
    except (ValueError, IndexError):
        return {"content": [{"type": "text", "text": json.dumps({"success": False, "error": "month must be YYYY-MM"})}]}

    last_day = calendar.monthrange(year, mon)[1]
    date_from = f"{year}-{mon:02d}-01"
    date_to = f"{year}-{mon:02d}-{last_day:02d}"
    today = datetime.now().date()

    # Fetch schedule
    schedule_resp = requests.get(
        f"{config.TEMPO_BASE_URL}/user-schedule",
        params={"from": date_from, "to": date_to, "accountId": jira_account_id},
        headers=_HEADERS(),
    )
    if not schedule_resp.ok:
        return {"content": [{"type": "text", "text": json.dumps({"success": False, "status": schedule_resp.status_code, "error": schedule_resp.text[:500]})}]}

    schedule_days = schedule_resp.json().get("results", [])
    working_days = sorted(
        [d["date"] for d in schedule_days if d.get("requiredSeconds", 0) > 0]
    )
    if not working_days:
        return {"content": [{"type": "text", "text": json.dumps({"success": True, "month": month, "underlogged_days": []})}]}

    total_required_seconds = sum(d.get("requiredSeconds", 0) for d in schedule_days)
    num_working_days = len(working_days)
    per_day_seconds = total_required_seconds // num_working_days
    last_day_seconds = total_required_seconds - per_day_seconds * (num_working_days - 1)

    # Fetch all worklogs for the month up to yesterday
    yesterday = (today - timedelta(days=1)).isoformat()
    worklogs_resp = requests.get(
        f"{config.TEMPO_BASE_URL}/worklogs",
        params={"from": date_from, "to": yesterday, "accountId": jira_account_id},
        headers=_HEADERS(),
    )
    logged_by_date: dict[str, int] = {}
    if worklogs_resp.ok:
        for w in worklogs_resp.json().get("results", []):
            d = w.get("startDate", "")
            logged_by_date[d] = logged_by_date.get(d, 0) + w.get("timeSpentSeconds", 0)

    last_working_day = working_days[-1]
    underlogged = []
    for day in working_days:
        if day >= today.isoformat():
            break
        expected = last_day_seconds if day == last_working_day else per_day_seconds
        logged = logged_by_date.get(day, 0)
        if logged < expected:
            underlogged.append({
                "date": day,
                "logged_hours": round(logged / 3600, 2),
                "expected_hours": round(expected / 3600, 2),
                "missing_hours": round((expected - logged) / 3600, 2),
            })

    return {"content": [{"type": "text", "text": json.dumps({
        "success": True,
        "month": month,
        "per_day_hours": round(per_day_seconds / 3600, 2),
        "last_day_hours": round(last_day_seconds / 3600, 2),
        "underlogged_days": underlogged,
    })}]}


# ── Send reminder ────────────────────────────────────────────────────────────

@tool(
    "send_reminder",
    (
        "Send a rich reminder message to the user: today's logging status, previous underlogged days, "
        "and today's Google Calendar meetings. Use when the user asks for a reminder about logging."
    ),
    {"slack_user_id": str, "jira_account_id": str, "google_calendar_id": str, "channel_id": str},
)
async def send_reminder(args):
    from reminder import build_reminder_message

    slack_user_id = args["slack_user_id"]
    jira_account_id = args.get("jira_account_id", "")
    google_calendar_id = args.get("google_calendar_id", "")
    channel_id = args.get("channel_id", "")

    if _slack_client is None:
        return {"content": [{"type": "text", "text": '{"error": "Slack client not initialized"}'}]}

    fallback, blocks = build_reminder_message(jira_account_id, google_calendar_id)

    if channel_id:
        channel = channel_id
    else:
        conv = _slack_client.conversations_open(users=[slack_user_id])
        channel = conv["channel"]["id"]

    result = _slack_client.chat_postMessage(channel=channel, text=fallback, blocks=blocks)
    return {"content": [{"type": "text", "text": json.dumps({"success": result["ok"]})}]}


# ── MCP Server ──────────────────────────────────────────────────────────────

custom_tools_server = create_sdk_mcp_server(
    "jibot-tools",
    tools=[log_jira_worklog, send_slack_message, confirm_time_entries, get_calendar_events,
           get_tempo_worklogs, get_tempo_monthly_summary, get_tempo_underlogged_days, send_reminder],
)
