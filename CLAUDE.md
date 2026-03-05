# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Jibot** — A Slack bot that lets users log work hours to Jira via natural language. Users describe their work in Slack DMs, Claude AI parses it, searches Jira for matching issues, presents a confirmation UI, and logs time entries.

## Commands

```bash
# Install dependencies
python -m pip install -r requirements.txt

# Run the app (Socket Mode, no webhook server needed)
python app.py
```

No test suite or linter is configured.

## Required Environment Variables (.env)

`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `ANTHROPIC_API_KEY`, `JIRA_URL`, `JIRA_USERNAME`, `JIRA_API_TOKEN`. Optional: `REMINDER_HOUR` (default 9), `REMINDER_MINUTE` (default 0), `TEMPO_API_TOKEN` (Tempo Cloud API token for worklog queries), `GOOGLE_SA_KEY_PATH`.

## Architecture

```
Slack DM → slack_handlers.py → agent.py (Claude + MCP) → tools.py → Jira/Slack APIs
```

- **app.py** — Entry point. Initializes DB, Slack Bolt app, scheduler, and starts Socket Mode.
- **agent.py** — Claude Agent SDK client with two MCP servers: `mcp-atlassian` (Jira search via `uvx`) and custom `jibot-tools`. Contains the system prompt. Two async functions: `run_agent()` for parsing work descriptions, `run_agent_confirm()` for executing confirmed time logs.
- **tools.py** — Three MCP tools: `log_jira_worklog` (POST to Jira REST API), `send_slack_message` (DM via Slack), `confirm_time_entries` (Block Kit confirmation UI). Uses `create_sdk_mcp_server()`.
- **slack_handlers.py** — Slack Bolt event/action handlers. Sync handlers bridge to async agent calls via `asyncio.run_until_complete()`. Handles `register` command, DM messages, confirm/cancel button actions.
- **db.py** — SQLite wrapper. Single `users` table mapping `slack_user_id` → `jira_account_id`.
- **scheduler.py** — APScheduler cron job for daily reminder DMs to all registered users.
- **config.py** — Loads `.env` via `python-dotenv`, exports config as module-level constants.

## Key Patterns

- **Async/sync boundary**: Slack Bolt handlers are synchronous but call async agent functions. The bridge uses `asyncio.run_until_complete()`.
- **MCP server setup**: The Jira MCP server is launched as a subprocess (`uvx mcp-atlassian`). Custom tools use `create_sdk_mcp_server()` from `claude-agent-sdk`.
- **User registration**: Users must send `register <jira-account-id>` before the bot can log time on their behalf. Mapping stored in SQLite.
