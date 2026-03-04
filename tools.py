"""Custom MCP tools for Jibot: worklog logging, Slack messaging, confirmation."""

import json
import requests
from claude_agent_sdk import tool, create_sdk_mcp_server
import config

# ── Jira worklog ────────────────────────────────────────────────────────────

@tool(
    "log_jira_worklog",
    "Log a worklog entry to a Jira issue. Returns the created worklog or error.",
    {"issue_key": str, "time_spent_seconds": int, "comment": str, "jira_account_id": str},
)
async def log_jira_worklog(args):
    issue_key = args["issue_key"]
    time_spent_seconds = args["time_spent_seconds"]
    comment = args.get("comment", "")
    jira_account_id = args.get("jira_account_id", "")

    url = f"{config.JIRA_URL}/rest/api/3/issue/{issue_key}/worklog"
    payload = {
        "timeSpentSeconds": time_spent_seconds,
        "comment": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": comment or "Logged via Jibot"}],
                }
            ],
        },
    }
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
        "entries_json is a JSON array of objects with keys: issue_key, summary, duration_seconds, comment."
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
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*{entry['issue_key']}* — {entry.get('summary', '')}\n"
                        f"Duration: *{hours:.1f}h* | {entry.get('comment', '')}"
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


# ── MCP Server ──────────────────────────────────────────────────────────────

custom_tools_server = create_sdk_mcp_server(
    "jibot-tools",
    tools=[log_jira_worklog, send_slack_message, confirm_time_entries],
)
