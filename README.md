# Jibot

A Slack bot that lets users log work hours to Jira via natural language. Describe your work in a Slack DM, and Jibot will parse it, find matching Jira issues, and log time entries for you. Optionally integrates with Google Calendar to log meetings.

## Prerequisites

- Python 3.11+
- A Slack workspace with admin access
- A Jira Cloud instance
- (Optional) A Google Cloud project for calendar integration

## Setup

### 1. Clone and install dependencies

```bash
git clone <repo-url>
cd t1a-hackathon-2026
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Create a Slack App

1. Go to [api.slack.com/apps](https://api.slack.com/apps) and create a new app
2. Enable **Socket Mode** (under Settings) — generate an App-Level Token with `connections:write` scope
3. Add the following **Bot Token Scopes** (under OAuth & Permissions):
   - `chat:write`
   - `im:history`
   - `im:read`
   - `im:write`
   - `users:read`
   - `users:read.email`
4. Enable **Events** (under Event Subscriptions) and subscribe to:
   - `message.im`
5. Install the app to your workspace

### 3. Get Jira API credentials

1. Go to [id.atlassian.com/manage-profile/security/api-tokens](https://id.atlassian.com/manage-profile/security/api-tokens)
2. Create an API token
3. Note your Jira instance URL (e.g. `https://yourorg.atlassian.net`) and the email associated with the token

### 4. Get Tempo API token

1. In Jira, go to **Apps → Tempo → Settings → API Integration**
2. Click **New Token**, give it a name, and copy the token
3. Add it to `.env` as `TEMPO_API_TOKEN`

> Tempo is optional. Without it the bot can still log time — it just won't be able to answer questions about logged or remaining hours.

### 5. Configure environment variables

Create a `.env` file in the project root:

```env
# Slack
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_APP_TOKEN=xapp-your-app-token

# Anthropic
ANTHROPIC_API_KEY=sk-ant-your-key

# Jira
JIRA_URL=https://yourorg.atlassian.net
JIRA_USERNAME=your-email@example.com
JIRA_API_TOKEN=your-jira-api-token

# Tempo (optional)
TEMPO_API_TOKEN=your-tempo-api-token

# Scheduler (optional, defaults shown)
REMINDER_HOUR=9
REMINDER_MINUTE=0

# Google Calendar (optional)
GOOGLE_SA_KEY_PATH=/absolute/path/to/your-service-account-key.json
```

### 6. (Optional) Google Calendar integration

To let Jibot read users' calendars and log meetings:

1. Create a project in [Google Cloud Console](https://console.cloud.google.com)
2. Enable the **Google Calendar API** (APIs & Services > Library)
3. Create a **Service Account** (APIs & Services > Credentials > Create Credentials > Service account)
4. Go to the service account's **Keys** tab, create a JSON key, and download it
5. Set `GOOGLE_SA_KEY_PATH` in `.env` to the absolute path of the downloaded JSON key
6. Each user must **share their Google Calendar** with the service account email (found as `client_email` in the JSON key) with "See all event details" permission

### 7. Run

```bash
source .venv/bin/activate
python app.py
```

The bot connects via Socket Mode — no webhook server or public URL needed.

## Usage

DM the bot in Slack:

| Command | Description |
|---|---|
| `set-jira <email>` | Link your Jira account by email |
| `calendar <email>` | Link your Google Calendar (must be shared with the service account) |
| `reminder HH:MM` | Set a daily reminder to log time |
| Free-text message | Describe your work and the bot will parse it and propose Jira time entries |

### Examples

**Logging time:**
- `"2h on PROJ-123 fixing login bug"`
- `"1.5h code review, 30min standup"`
- `"log my meetings from today"` (requires calendar integration)

**Tempo — viewing logged time:**
- `"What did I log today?"`
- `"Show me my hours for this week"`
- `"How much did I log in February?"`

**Tempo — remaining hours:**
- `"How much time do I still need to log this month?"`
- `"How many hours left to log?"`

## Docker

### Files

- **`Dockerfile`** — Multi-stage build: stage 1 installs Python dependencies via `uv`, stage 2 copies only the installed packages into a lean runtime image. No `pip` in the final image.
- **`.dockerignore`** — Excludes secrets (`.env`), database files, tests, and dev tooling from the build context.

### Build

```bash
docker build -t jibot .
```

### Run

```bash
docker run --env-file .env jibot
```

Run in the background:

```bash
docker run -d --name jibot --env-file .env jibot
```

View logs:

```bash
docker logs -f jibot
```

### Database

The SQLite database (`jibot.db`) is stored inside the container at `/app/jibot.db` and is recreated on each restart. Users will need to re-register after a container restart.

For persistent storage across restarts consider [Amazon EFS](https://aws.amazon.com/efs/) (ECS) or a managed database such as DynamoDB.

## Architecture

```
Slack DM -> slack_handlers.py -> agent.py (Claude + MCP) -> tools.py -> Jira/Slack/Google APIs
```

- **app.py** — Entry point. Initializes DB, Slack Bolt app, scheduler, starts Socket Mode.
- **agent.py** — Claude Agent SDK client with MCP servers for Jira search and custom tools.
- **tools.py** — MCP tools: `log_jira_worklog`, `send_slack_message`, `confirm_time_entries`, `get_calendar_events`, `get_tempo_worklogs`, `get_tempo_monthly_summary`.
- **slack_handlers.py** — Slack event/action handlers, bridges sync Bolt handlers to async agent calls.
- **db.py** — SQLite storage for user mappings (Slack -> Jira + Google Calendar).
- **scheduler.py** — APScheduler cron job for daily reminders.
- **config.py** — Loads `.env` and exports config constants.
