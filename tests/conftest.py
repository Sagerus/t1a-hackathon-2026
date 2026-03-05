"""
Patch external dependencies before any module is imported.
Must run before all test files.
"""
import os
import sys
from unittest.mock import MagicMock

# Satisfy config.py required env vars
for key, val in {
    "SLACK_BOT_TOKEN": "xoxb-test",
    "SLACK_APP_TOKEN": "xapp-test",
    "ANTHROPIC_API_KEY": "sk-test",
    "JIRA_URL": "https://test.atlassian.net",
    "JIRA_USERNAME": "test@test.com",
    "JIRA_API_TOKEN": "test-token",
}.items():
    os.environ.setdefault(key, val)

# Mock modules with heavy external deps so test files can import
# slack_handlers / reminder without installing claude_agent_sdk, slack_bolt, etc.
for mod in ("agent", "scheduler", "claude_agent_sdk", "tools"):
    sys.modules.setdefault(mod, MagicMock())
