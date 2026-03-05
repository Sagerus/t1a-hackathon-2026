"""Slack Bolt event and action handlers."""

import asyncio
import logging
import time

import requests
from slack_bolt import App

from agent import run_agent, run_agent_confirm
from db import get_user, upsert_user, update_user_reminder, update_user_calendar
from scheduler import schedule_user_reminder
import config


logger = logging.getLogger(__name__)

# In-memory onboarding state per user
# values: "awaiting_email" | "awaiting_reminder" | "awaiting_calendar"
_onboarding_state: dict[str, str] = {}

# Cached data collected during onboarding (e.g. slack email)
_onboarding_data: dict[str, dict] = {}

# Per-user conversation history: {slack_user_id: [{"role": "user"|"assistant", "content": str, "ts": float}]}
_conversation_history: dict[str, list[dict]] = {}



def _get_history(slack_user_id: str) -> list[dict]:
    """Return recent conversation history for a user, pruning expired entries."""
    messages = _conversation_history.get(slack_user_id, [])
    if not messages:
        return []
    now = time.time()
    if now - messages[-1]["ts"] > config.HISTORY_TTL_SECONDS:
        _conversation_history.pop(slack_user_id, None)
        return []
    return messages


def _append_history(slack_user_id: str, role: str, content: str) -> None:
    """Append a message to user's conversation history, trimming to MAX."""
    if slack_user_id not in _conversation_history:
        _conversation_history[slack_user_id] = []
    _conversation_history[slack_user_id].append({
        "role": role,
        "content": content,
        "ts": time.time(),
    })
    if len(_conversation_history[slack_user_id]) > config.MAX_HISTORY_MESSAGES:
        _conversation_history[slack_user_id] = _conversation_history[slack_user_id][-config.MAX_HISTORY_MESSAGES:]


def _start_onboarding(slack_user_id: str, slack_email: str, say) -> None:
    """Step 1: Send welcome message and ask for Jira email."""
    _onboarding_state[slack_user_id] = "awaiting_email"
    _onboarding_data[slack_user_id] = {"slack_email": slack_email}
    say(
        blocks=[
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "👋 Привет! Я Jibot"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        "Помогу логировать время в Jira. Для начала нужно настроить аккаунт.\n\n"
                        "*Введи email, под которым ты зарегистрирован в Jira:*"
                    ),
                },
            },
        ],
        text="Привет! Я Jibot — введи свой Jira email для начала работы.",
    )


def _ask_reminder_time(slack_user_id: str, display_name: str, say) -> None:
    """Step 2: Ask whether user wants a daily reminder."""
    _onboarding_state[slack_user_id] = "awaiting_reminder"
    say(
        blocks=[
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"✅ Аккаунт найден: *{display_name}*\n\n"
                        "Хочешь получать ежедневное напоминание логировать время?"
                    ),
                },
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Да, введу время"},
                        "action_id": "onboarding_set_reminder",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Пропустить"},
                        "action_id": "onboarding_skip_reminder",
                    },
                ],
            },
        ],
        text=f"Аккаунт найден: {display_name}. Хочешь настроить напоминание?",
    )


def _check_calendar_access(email: str) -> bool:
    """Check if the service account has access to the given Google Calendar."""
    if not config.GOOGLE_SA_KEY_PATH:
        return False
    try:
        from tools import _get_calendar_service
        service = _get_calendar_service()
        if service is None:
            return False
        service.events().list(calendarId=email, maxResults=1).execute()
        return True
    except Exception:
        return False


def _ask_calendar_setup(slack_user_id: str, say) -> None:
    """Step 3: Ask about Google Calendar sync."""
    if not config.GOOGLE_SA_KEY_PATH:
        _finish_onboarding(slack_user_id, say)
        return

    slack_email = _onboarding_data.get(slack_user_id, {}).get("slack_email", "")

    if slack_email and _check_calendar_access(slack_email):
        update_user_calendar(slack_user_id, slack_email)
        _onboarding_state.pop(slack_user_id, None)
        _onboarding_data.pop(slack_user_id, None)
        say(
            blocks=[
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            f"📅 Google Calendar настроен автоматически: `{slack_email}`\n"
                            "Сменить можно командой `set-calendar <email>`\n\n"
                            "Всё готово! Теперь можешь писать мне что логировать 🎉"
                        ),
                    },
                }
            ],
            text=f"Google Calendar настроен: {slack_email}. Всё готово!",
        )
    else:
        _onboarding_state[slack_user_id] = "awaiting_calendar"
        say(
            blocks=[
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            "📅 *Синхронизация с Google Calendar*\n\n"
                            "Введи email Google-аккаунта для синхронизации с календарём "
                            "или пропусти этот шаг:"
                        ),
                    },
                },
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Пропустить"},
                            "action_id": "onboarding_skip_calendar",
                        },
                    ],
                },
            ],
            text="Введи email Google Calendar или нажми Пропустить.",
        )


def _finish_onboarding(slack_user_id: str, say) -> None:
    _onboarding_state.pop(slack_user_id, None)
    _onboarding_data.pop(slack_user_id, None)
    say("Всё готово! Теперь можешь писать мне что логировать 🎉")


def _handle_onboarding_step(text: str, slack_user_id: str, say) -> None:
    """Route onboarding message based on current state."""
    state = _onboarding_state.get(slack_user_id)

    if state == "awaiting_email":
        email = _extract_email(text)
        account_id, display_name = _lookup_jira_account(email)
        if not account_id:
            say(
                f"Не удалось найти аккаунт Jira с email `{email}`.\n"
                "Проверь правильность адреса и введи email ещё раз:"
            )
            return
        upsert_user(slack_user_id, account_id, display_name)
        logger.info("Onboarding: registered %s -> Jira %s (%s)", slack_user_id, account_id, display_name)
        _ask_reminder_time(slack_user_id, display_name, say)

    elif state == "awaiting_reminder":
        parts = text.strip().split(":")
        if len(parts) != 2:
            say("Введи время в формате `HH:MM`, например: `09:00`")
            return
        try:
            hour = int(parts[0])
            minute = int(parts[1])
        except ValueError:
            say("Введи время в формате `HH:MM`, например: `09:00`")
            return
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            say("Некорректное время. Часы: 0–23, минуты: 0–59.")
            return
        update_user_reminder(slack_user_id, hour, minute)
        schedule_user_reminder(slack_user_id, hour, minute)
        say(f"Буду напоминать каждый день в *{hour:02d}:{minute:02d}*.")
        _ask_calendar_setup(slack_user_id, say)

    elif state == "awaiting_calendar":
        email = _extract_email(text)
        if not _check_calendar_access(email):
            say(
                f"Не удалось получить доступ к Google Calendar `{email}`.\n"
                "Убедись, что календарь расшарен на сервисный аккаунт, и попробуй снова, "
                "или нажми *Пропустить* ниже."
            )
            return
        update_user_calendar(slack_user_id, email)
        _onboarding_state.pop(slack_user_id, None)
        _onboarding_data.pop(slack_user_id, None)
        say(
            f"📅 Google Calendar подключён: `{email}`\n\n"
            "Всё готово! Теперь можешь писать мне что логировать 🎉"
        )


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
    """Try to auto-register a Slack user by finding their Jira account via Slack profile email."""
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


def _handle_set_jira(text: str, slack_user_id: str, say):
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

    upsert_user(slack_user_id, account_id, display_name)
    say(f"Готово! Твой Jira-аккаунт обновлён: *{display_name}* (`{account_id}`)")


def _handle_set_calendar(text: str, slack_user_id: str, say):
    user = get_user(slack_user_id)
    if not user:
        say("Сначала зарегистрируйся: `set-jira <email>`")
        return

    parts = text.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        say("Использование: `set-calendar <google-email>`")
        return

    email = _extract_email(parts[1])
    if not _check_calendar_access(email):
        say(
            f"Не удалось получить доступ к Google Calendar `{email}`.\n"
            "Убедись, что календарь расшарен на сервисный аккаунт, и попробуй снова."
        )
        return

    update_user_calendar(slack_user_id, email)
    say(f"📅 Google Calendar обновлён: `{email}`")


def register_handlers(app: App):
    """Register all Slack event and action handlers on the Bolt app."""

    @app.event({"type": "message", "subtype": None})
    def handle_dm(event, say, client):
        logger.info("Received message event: %s", event)

        if event.get("channel_type") != "im":
            return
        if event.get("bot_id"):
            return

        slack_user_id = event["user"]
        text = event.get("text", "").strip()

        if not text:
            return

        logger.info("Processing DM text: %r (lower: %r)", text, text.lower())

        # Route to onboarding if user is in setup flow
        if slack_user_id in _onboarding_state:
            _handle_onboarding_step(text, slack_user_id, say)
            return

        # Check for registration command
        if text.lower().startswith("register "):
            _handle_register(text, slack_user_id, say)
            return

        # Check for reminder command
        if text.lower().startswith("reminder"):
            _handle_reminder(text, slack_user_id, say)
            return

        # Handle set-jira command
        if text.lower().startswith("set-jira"):
            _handle_set_jira(text, slack_user_id, say)
            return

        # Handle set-calendar command
        if text.lower().startswith("set-calendar"):
            _handle_set_calendar(text, slack_user_id, say)
            return

        # Handle calendar command (legacy)
        if text.lower().startswith("calendar "):
            _handle_calendar(text, slack_user_id, say)
            return

        # Look up user's Jira account, auto-register if not found
        user = get_user(slack_user_id)
        if not user:
            user = _auto_register(slack_user_id, client)
            if not user:
                # Cache Slack email for calendar setup during onboarding
                try:
                    info = client.users_info(user=slack_user_id)
                    slack_email = info["user"]["profile"].get("email", "")
                except Exception:
                    slack_email = ""
                _start_onboarding(slack_user_id, slack_email, say)
                return
            say(
                f"👋 Привет! Я автоматически нашёл твой Jira-аккаунт: *{user['jira_display_name']}*.\n"
                "Теперь можешь писать мне что логировать.\n"
                "Чтобы настроить напоминание: `reminder HH:MM`, например: `reminder 09:00`\n"
                "Если аккаунт определился неверно — смени его командой `set-jira <email>`"
            )

        jira_account_id = user["jira_account_id"]
        google_calendar_id = user.get("google_calendar_id", "")
        slack_channel_id = event["channel"]

        # Post a processing message
        processing_msg = client.chat_postMessage(
            channel=slack_channel_id,
            text=":hourglass_flowing_sand: Working on it...",
        )
        processing_ts = processing_msg["ts"]

        # Build conversation history for context
        _append_history(slack_user_id, "user", text)
        history = _get_history(slack_user_id)

        # Run the agent (blocking in a thread since Bolt uses sync handlers)
        try:
            result = asyncio.get_event_loop().run_until_complete(
                run_agent(text, slack_user_id, jira_account_id, slack_channel_id, google_calendar_id, conversation_history=history)
            )
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                result = loop.run_until_complete(
                    run_agent(text, slack_user_id, jira_account_id, slack_channel_id, google_calendar_id, conversation_history=history)
                )
            finally:
                loop.close()

        # Store agent response in history
        if result:
            _append_history(slack_user_id, "assistant", result)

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

        # Store confirm result in history so follow-ups have context
        if result:
            _append_history(slack_user_id, "assistant", result)
            say(result)
        else:
            _append_history(slack_user_id, "assistant", "Time entries logged successfully!")
            _conversation_history.pop(slack_user_id, None)
            say("Time entries logged successfully!")

    @app.action("cancel_log")
    def handle_cancel(ack, body, say):
        ack()
        slack_user_id = body["user"]["id"]
        _conversation_history.pop(slack_user_id, None)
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

    @app.action("onboarding_set_reminder")
    def handle_onboarding_set_reminder(ack, body, say):
        ack()
        slack_user_id = body["user"]["id"]
        _onboarding_state[slack_user_id] = "awaiting_reminder"
        say("Введи желаемое время напоминания в формате `HH:MM`, например: `09:00`")

    @app.action("onboarding_skip_reminder")
    def handle_onboarding_skip_reminder(ack, body, say):
        ack()
        slack_user_id = body["user"]["id"]
        _ask_calendar_setup(slack_user_id, say)

    @app.action("onboarding_skip_calendar")
    def handle_onboarding_skip_calendar(ack, body, say):
        ack()
        slack_user_id = body["user"]["id"]
        _finish_onboarding(slack_user_id, say)


def _handle_register(text: str, slack_user_id: str, say):
    parts = text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        say("Usage: `register <jira-account-id>` (optionally: `register <jira-account-id> <display-name>`)")
        return

    rest = parts[1].strip().split(maxsplit=1)
    jira_account_id = rest[0]
    display_name = rest[1] if len(rest) > 1 else ""

    upsert_user(slack_user_id, jira_account_id, display_name)
    say(f"Registered! Jira account `{jira_account_id}` linked to your Slack account.")


def _handle_calendar(text: str, slack_user_id: str, say):
    """Legacy calendar command."""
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
        say("You need to register first. Use: `register <jira-account-id>`")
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
    say(f"Got it! I'll remind you to log your time every day at *{hour:02d}:{minute:02d}*.")
