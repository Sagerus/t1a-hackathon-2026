"""Entry point: Slack Bolt + APScheduler + Claude Agent SDK."""

import logging
import os
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

import config
from db import init_db
from slack_handlers import register_handlers
from scheduler import start_scheduler
from tools import set_slack_client

_log_level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
logging.basicConfig(level=_log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def main():
    # Initialize database
    init_db()

    # Create Slack Bolt app
    app = App(token=config.SLACK_BOT_TOKEN)

    # Log every incoming event/command/action
    @app.middleware
    def log_all_requests(body, next, logger):
        logger.info("Incoming request: type=%s, event=%s", body.get("type"), body.get("event", {}).get("type"))
        logger.debug("Full body: %s", body)
        next()

    # Wire up the Slack web client for custom tools
    set_slack_client(app.client)

    # Register Slack event/action handlers
    register_handlers(app)

    # Start the daily reminder scheduler
    start_scheduler(app.client)

    # Run in Socket Mode
    logger.info("Starting Jibot in Socket Mode...")
    handler = SocketModeHandler(app, config.SLACK_APP_TOKEN)
    handler.start()


if __name__ == "__main__":
    main()
