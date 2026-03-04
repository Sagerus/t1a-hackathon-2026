"""Slack Bolt event and action handlers."""

import asyncio
import logging

import requests
from slack_bolt import App

from agent import run_agent, run_agent_confirm
from db import get_user, upsert_user, update_user_reminder, update_user_calendar
from scheduler import schedule_user_reminder
import config


logger = logging.getLogger(__name__)


def _lookup_jira_account(email: str) -> tuple[str, str]:
    """Search Jira for a user by email. Returns (account_id, display_name) or ('', '')."""
    try:
        resp = requests.get(
            f"{config.JIRA_URL}/rest/api/3/user/search",
            params={"query": email},
            auth=(config.JIRA_USERNAME, config.JIRA_API_TOKEN),
            headers={"Accept": "application/json"},
        )
        if resp.ok:
            users = resp.json()
            if users:
                user = users[0]
                return user.get("accountId", ""), user.get("displayName", "")
    except Exception:
        logger.exception("Failed to look up Jira account for %s", email)
    return "", ""


def _auto_register(slack_user_id: str, client) -> dict | None:
    """Try to auto-register a Slack user by finding their Jira account via email.

    Checks for a manual override in .env first, then falls back to Slack profile email.
    """
    # Check for manually set override email first
    email = config.get_jira_email_override(slack_user_id)

    if not email:
        try:
            info = client.users_info(user=slack_user_id)
            email = info["user"]["profile"].get("email", "")
        except Exception:
            logger.exception("Failed to get Slack user info for %s", slack_user_id)
            return None

    if not email:
        return None

    account_id, display_name = _lookup_jira_account(email)
    if not account_id:
        return None

    upsert_user(slack_user_id, account_id, display_name)
    logger.info("Auto-registered %s -> Jira %s (%s) via %s", slack_user_id, account_id, display_name, email)
    return {"jira_account_id": account_id, "jira_display_name": display_name}


def _extract_email(raw: str) -> str:
    """Strip Slack's mailto formatting: <mailto:foo@bar.com|foo@bar.com> -> foo@bar.com"""
    import re
    match = re.match(r"<mailto:([^|>]+)[|>]", raw.strip())
    return match.group(1) if match else raw.strip()


def _handle_set_jira(text: str, slack_user_id: str, client, say) -> None:
    """Handle 'set-jira <email>' command — save override and re-register."""
    parts = text.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        say("Использование: `set-jira <email>` — укажи email, под которым ты зарегистрирован в Jira.")
        return

    email = _extract_email(parts[1])

    account_id, display_name = _lookup_jira_account(email)
    if not account_id:
        say(
            f"Не удалось найти аккаунт Jira с email `{email}`.\n"
            "Проверь правильность адреса и попробуй снова."
        )
        return

    config.set_jira_email_override(slack_user_id, email)
    upsert_user(slack_user_id, account_id, display_name)
    say(
        f"Готово! Теперь твой Jira-аккаунт: *{display_name}* (`{account_id}`)\n"
        f"Email сохранён в конфиге: `{email}`"
    )


def register_handlers(app: App):
    """Register all Slack event and action handlers on the Bolt app."""

    @app.event({"type": "message", "subtype": None})
    def handle_dm(event, say, client):
        logger.info("Received message event: %s", event)

        # Only handle DMs (im channel type)
        if event.get("channel_type") != "im":
            return
        # Ignore bot messages
        if event.get("bot_id"):
            return

        slack_user_id = event["user"]
        text = event.get("text", "").strip()

        if not text:
            return

        logger.info(
            "Processing DM text: %r (lower: %r)", text, text.lower()
        )

        # Check for registration command
        if text.lower().startswith("register "):
            _handle_register(text, slack_user_id, say)
            return

        # Check for reminder command
        if text.lower().startswith("reminder"):
            _handle_reminder(text, slack_user_id, say)
            return

        # Handle set-jira command
        if text.lower().startswith("set-jira "):
            _handle_set_jira(text, slack_user_id, client, say)
            return

        # Handle calendar command
        if text.lower().startswith("calendar "):
            _handle_calendar(text, slack_user_id, say)
            return

        # Look up user's Jira account, auto-register if not found

        user = get_user(slack_user_id)
        if not user:
            user = _auto_register(slack_user_id, client)
            if not user:
                say(
                    "Не удалось автоматически найти ваш аккаунт Jira по email из Slack.\n"
                    "Укажите вручную: `set-jira <ваш-jira-email>`"
                )
                return

        jira_account_id = user["jira_account_id"]
        google_calendar_id = user.get("google_calendar_id", "")
        slack_channel_id = event["channel"]

        # Post a processing message
        processing_msg = client.chat_postMessage(
            channel=slack_channel_id,
            text=":hourglass_flowing_sand: Working on it...",
        )
        processing_ts = processing_msg["ts"]

        # Run the agent (blocking in a thread since Bolt uses sync handlers)
        try:
            result = asyncio.get_event_loop().run_until_complete(
                run_agent(text, slack_user_id, jira_account_id, slack_channel_id, google_calendar_id)
            )
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                result = loop.run_until_complete(
                    run_agent(text, slack_user_id, jira_account_id, slack_channel_id, google_calendar_id)
                )
            finally:
                loop.close()

        # Delete the processing message
        try:
            client.chat_delete(channel=slack_channel_id, ts=processing_ts)
        except Exception:
            logger.exception("Failed to delete processing message")

        if result:
            say(result)

    @app.action("confirm_log")
    def handle_confirm(ack, body, say):
        ack()
        slack_user_id = body["user"]["id"]
        entries_json = body["actions"][0]["value"]

        user = get_user(slack_user_id)
        jira_account_id = user["jira_account_id"] if user else ""

        channel = body["channel"]["id"]
        ts = body["message"]["ts"]

        # Update the message to show processing
        try:
            app.client.chat_update(
                channel=channel,
                ts=ts,
                text="Logging your time entries...",
                blocks=[
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": "Logging your time entries..."},
                    }
                ],
            )
        except Exception:
            logger.exception("Failed to update confirmation message")

        try:
            result = asyncio.get_event_loop().run_until_complete(
                run_agent_confirm(entries_json, slack_user_id, jira_account_id, channel)
            )
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                result = loop.run_until_complete(
                    run_agent_confirm(entries_json, slack_user_id, jira_account_id, channel)
                )
            finally:
                loop.close()

        if result:
            say(result)
        else:
            say("Time entries logged successfully!")

    @app.action("cancel_log")
    def handle_cancel(ack, body, say):
        ack()
        try:
            channel = body["channel"]["id"]
            ts = body["message"]["ts"]
            app.client.chat_update(
                channel=channel,
                ts=ts,
                text="Time logging cancelled.",
                blocks=[
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": "Time logging cancelled."},
                    }
                ],
            )
        except Exception:
            logger.exception("Failed to update cancel message")


def _handle_register(text: str, slack_user_id: str, say):
    parts = text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        say("Usage: `register <jira-account-id>` (optionally: `register <jira-account-id> <display-name>`)")
        return

    rest = parts[1].strip().split(maxsplit=1)
    jira_account_id = rest[0]
    display_name = rest[1] if len(rest) > 1 else ""

    upsert_user(slack_user_id, jira_account_id, display_name)
    # Schedule default reminder for newly registered user
    from config import REMINDER_HOUR, REMINDER_MINUTE
    schedule_user_reminder(slack_user_id, REMINDER_HOUR, REMINDER_MINUTE)
    say(f"Registered! Jira account `{jira_account_id}` linked to your Slack account.")


def _handle_calendar(text: str, slack_user_id: str, say):
    user = get_user(slack_user_id)
    if not user:
        say("You need to register first. Use: `set-jira <your-jira-email>`")
        return

    parts = text.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        say("Usage: `calendar <your-google-calendar-email>`")
        return

    calendar_id = _extract_email(parts[1])
    update_user_calendar(slack_user_id, calendar_id)
    say(f"Google Calendar linked: `{calendar_id}`\nMake sure you've shared this calendar with the service account email.")


def _handle_reminder(text: str, slack_user_id: str, say):
    user = get_user(slack_user_id)
    if not user:
        say(
            "You need to register first. "
            "Use: `register <jira-account-id>`"
        )
        return

    tokens = text.split(maxsplit=1)
    if len(tokens) < 2 or not tokens[1].strip():
        say("Usage: `reminder HH:MM` (e.g., `reminder 17:30`)")
        return

    time_str = tokens[1].strip()
    parts = time_str.split(":")
    if len(parts) != 2:
        say("Usage: `reminder HH:MM` (e.g., `reminder 17:30`)")
        return

    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        say("Usage: `reminder HH:MM` (e.g., `reminder 17:30`)")
        return

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        say("Invalid time. Hours must be 0-23, minutes 0-59.")
        return

    update_user_reminder(slack_user_id, hour, minute)
    schedule_user_reminder(slack_user_id, hour, minute)
    say(
        f"Got it! I'll remind you to log your time every day "
        f"at *{hour:02d}:{minute:02d}*."
    )

