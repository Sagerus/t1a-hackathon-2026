import logging
import os
import re
from dotenv import load_dotenv

load_dotenv()

# Slack
SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_APP_TOKEN = os.environ["SLACK_APP_TOKEN"]

# Anthropic
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]

# Jira
JIRA_URL = os.environ["JIRA_URL"]
JIRA_USERNAME = os.environ["JIRA_USERNAME"]
JIRA_API_TOKEN = os.environ["JIRA_API_TOKEN"]


# Google Calendar (Service Account)
GOOGLE_SA_KEY_PATH = os.environ.get("GOOGLE_SA_KEY_PATH", "")

# Tempo
TEMPO_API_TOKEN = os.environ.get("TEMPO_API_TOKEN", "")

TEMPO_BASE_URL = "https://api.tempo.io/4"

# Conversation history
MAX_HISTORY_MESSAGES = int(os.environ.get("MAX_HISTORY_MESSAGES", "20"))
HISTORY_TTL_SECONDS = int(os.environ.get("HISTORY_TTL_SECONDS", "3600"))

_ENV_PATH = os.path.join(os.path.dirname(__file__), ".env")


def _env_key(slack_user_id: str) -> str:
    return f"JIRA_EMAIL_OVERRIDE_{slack_user_id}"


def get_jira_email_override(slack_user_id: str) -> str:
    """Return the saved Jira email override for a Slack user, or empty string."""
    return os.environ.get(_env_key(slack_user_id), "")


def set_jira_email_override(slack_user_id: str, email: str) -> None:
    """Save a Jira email override for a Slack user to .env and os.environ."""
    key = _env_key(slack_user_id)
    os.environ[key] = email

    try:
        with open(_ENV_PATH, "r") as f:
            content = f.read()

        pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
        new_line = f"{key}={email}"

        if pattern.search(content):
            content = pattern.sub(new_line, content)
        else:
            content = content.rstrip("\n") + f"\n\n# Jira email overrides\n{new_line}\n"

        with open(_ENV_PATH, "w") as f:
            f.write(content)
    except Exception as e:
        logging.getLogger(__name__).warning("Could not write to .env: %s", e)
