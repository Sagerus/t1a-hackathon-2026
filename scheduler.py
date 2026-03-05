"""APScheduler daily reminder jobs (per-user)."""

import logging
from apscheduler.schedulers.background import BackgroundScheduler

from db import get_all_users, get_user
from reminder import build_reminder_message

logger = logging.getLogger(__name__)

_scheduler = None
_slack_client = None


def start_scheduler(slack_client):
    global _scheduler, _slack_client
    _slack_client = slack_client

    _scheduler = BackgroundScheduler()
    _scheduler.start()

    # Create a job for each registered user that has a reminder set
    users = get_all_users()
    for user in users:
        hour = user.get("reminder_hour")
        minute = user.get("reminder_minute")
        if hour is not None and minute is not None:
            schedule_user_reminder(user["slack_user_id"], hour, minute)

    logger.info("Scheduler started with %d per-user reminder jobs", len(users))


def schedule_user_reminder(slack_user_id: str, hour: int, minute: int):
    """Add or replace a reminder job for a single user."""
    job_id = f"reminder_{slack_user_id}"
    # Remove existing job if present
    if _scheduler.get_job(job_id):
        _scheduler.remove_job(job_id)
    _scheduler.add_job(
        _send_reminder_to_user,
        "cron",
        hour=hour,
        minute=minute,
        id=job_id,
        args=[slack_user_id],
    )
    logger.info("Scheduled reminder for %s at %02d:%02d", slack_user_id, hour, minute)


def remove_user_reminder(slack_user_id: str):
    """Remove a user's reminder job."""
    job_id = f"reminder_{slack_user_id}"
    if _scheduler and _scheduler.get_job(job_id):
        _scheduler.remove_job(job_id)
        logger.info("Removed reminder for %s", slack_user_id)


def _send_reminder_to_user(slack_user_id: str):
    try:
        user = get_user(slack_user_id)
        jira_account_id = user.get("jira_account_id", "") if user else ""
        google_calendar_id = user.get("google_calendar_id", "") if user else ""

        fallback, blocks = build_reminder_message(jira_account_id, google_calendar_id)

        conv = _slack_client.conversations_open(users=[slack_user_id])
        channel = conv["channel"]["id"]
        _slack_client.chat_postMessage(channel=channel, text=fallback, blocks=blocks)
    except Exception:
        logger.exception("Failed to send reminder to %s", slack_user_id)
