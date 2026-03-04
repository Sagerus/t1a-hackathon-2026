"""APScheduler daily reminder job."""

import logging
from apscheduler.schedulers.background import BackgroundScheduler

from db import get_all_users
import config

logger = logging.getLogger(__name__)

_scheduler = None
_slack_client = None


def start_scheduler(slack_client):
    global _scheduler, _slack_client
    _slack_client = slack_client

    _scheduler = BackgroundScheduler()
    _scheduler.add_job(
        _send_reminders,
        "cron",
        hour=config.REMINDER_HOUR,
        minute=config.REMINDER_MINUTE,
        id="daily_reminder",
    )
    _scheduler.start()
    logger.info("Scheduler started: daily reminder at %02d:%02d", config.REMINDER_HOUR, config.REMINDER_MINUTE)


def _send_reminders():
    users = get_all_users()
    logger.info("Sending daily reminders to %d users", len(users))

    for user in users:
        try:
            conv = _slack_client.conversations_open(users=[user["slack_user_id"]])
            channel = conv["channel"]["id"]
            _slack_client.chat_postMessage(
                channel=channel,
                text=(
                    "Hey! Don't forget to log your time today.\n"
                    "Just tell me what you worked on, e.g.:\n"
                    "> 2h on PROJ-123 fixing login bug, 1h code review"
                ),
            )
        except Exception:
            logger.exception("Failed to send reminder to %s", user["slack_user_id"])
