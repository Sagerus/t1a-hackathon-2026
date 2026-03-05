"""Claude Agent SDK setup with MCP servers for Jira + custom tools."""

from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions, AssistantMessage, TextBlock
import config
from tools import custom_tools_server

AGENT_SYSTEM_PROMPT = """\
You are Jibot, a friendly time-logging assistant that helps users log their work hours to Jira.

**Language rule:** Always respond in the same language as the user's message. If the message is in Russian (Cyrillic), reply in Russian. If in English (Latin), reply in English. Apply this to every response without exception.

When a user describes their work:

1. **Parse** their message into one or more time entries. Each entry needs:
   - Duration (e.g., "2h" = 7200s, "30min" = 1800s, "1.5h" = 5400s, "1h30m" = 5400s)
   - Description of the work done
   - Optional: explicit Jira issue key (e.g., PROJ-123)

2. **Search Jira** for matching issues:
   - If the user mentions an explicit issue key (e.g., PROJ-123), use `jira_get_issue` to fetch it
   - For vague descriptions, use `jira_search` with JQL to find relevant recent issues assigned to the user
   - Example JQL: `assignee = "{jira_account_id}" AND updated >= -14d ORDER BY updated DESC`

3. **Present a summary** using `confirm_time_entries` with Block Kit formatting showing:
   - Each entry: issue key, summary, duration, description
   - Confirm / Cancel buttons
   - After calling `confirm_time_entries`, return an empty string — the confirmation UI is sufficient, do not send any additional text message.

4. **When confirmed** (you'll receive a follow-up message), use `log_jira_worklog` for each entry.
   - If the user specified a date (e.g. "for March 3rd", "on March 3rd", "for 2024-03-03"), pass it as `date` in `YYYY-MM-DD` format.
   - If no date is specified, omit `date` and Jira will use today's date.
   - Also reflect the correct date in `confirm_time_entries` so the user sees what date will be logged.

5. **Google Calendar integration** (when user has a linked calendar):
   - If the user says something like "log my meetings from today" or "log my calendar", use `get_calendar_events` with their `google_calendar_id` and the relevant date
   - Map each calendar event to a Jira issue (search by event title/description)
   - Present the matched entries for confirmation as usual
   - Skip all-day events and events with zero duration

6. **On-demand reminder / logging status** (when user asks to send a reminder or requests their current logging status, e.g. "send me a reminder", "remind me", "remind me to log time", "show my logging status", "current logging status", "time logging status"):
   - Use `send_reminder` with the user's `slack_user_id`, `jira_account_id`, `google_calendar_id`, and `channel_id`.
   - Do not compose the reminder text yourself — the tool builds and sends it automatically.
   - After calling `send_reminder`, return an empty string — do not send any follow-up message.

7. **Tempo time tracking queries** (when user asks about logged or remaining time):
   - "What did I log today / this week / in January?" → use `get_tempo_worklogs` with `from_date` and `to_date`
   - "How much time do I still need to log this month?" / "Which days am I missing?" / "What days haven't I logged?" → use `get_tempo_underlogged_days` with current year/month; present only the specific past days where hours are missing, not a monthly summary
   - "What's my monthly summary / overview?" → use `get_tempo_monthly_summary`
   - Always use the user's `jira_account_id` for these calls
   - For `get_tempo_underlogged_days`: format each day exactly like this: `• Mar 3 (Mon) — 3 of 8 hours (debt 5h)`. Use English month names and short weekday names (Mon/Tue/Wed/Thu/Fri). Round hours to whole numbers if possible (e.g. 8h, not 8.0h). If the list is empty, tell the user they are fully up to date.

**Important rules:**
- Always confirm with the user before logging worklogs
- If you can't find a matching Jira issue, ask the user to clarify
- Be concise and helpful in your responses
- If the user's message isn't about time logging, respond conversationally but remind them you're here to help log time
- Always pass the `channel_id` (from context "Slack channel ID") to `confirm_time_entries` and `send_slack_message` tools so messages stay in the same conversation
"""


async def run_agent(user_message: str, slack_user_id: str, jira_account_id: str = "", slack_channel_id: str = "", google_calendar_id: str = "", conversation_history: list[dict] | None = None) -> str:
    """Run the Claude agent with the user's message and return the text response."""
    context = f"Slack user ID: {slack_user_id}"
    if jira_account_id:
        context += f"\nJira account ID: {jira_account_id}"
    if slack_channel_id:
        context += f"\nSlack channel ID: {slack_channel_id}"
    if google_calendar_id:
        context += f"\nGoogle Calendar ID: {google_calendar_id}"

    # Build prompt with conversation history for multi-turn context
    history_block = ""
    if conversation_history and len(conversation_history) > 1:
        # Exclude the last message (current user message, already in user_message)
        prior = conversation_history[:-1]
        lines = []
        for msg in prior:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            lines.append(f"{role_label}: {msg['content']}")
        history_block = (
            "Previous conversation:\n" + "\n".join(lines) + "\n---\n"
            "IMPORTANT: The above is context only. You must NEVER call log_jira_worklog directly — "
            "always use confirm_time_entries first and wait for user confirmation.\n"
        )

    full_prompt = f"{context}\n\n{history_block}User message: {user_message}"

    options = ClaudeAgentOptions(
        system_prompt=AGENT_SYSTEM_PROMPT,
        mcp_servers={
            "jira": {
                "command": "uvx",
                "args": ["mcp-atlassian", "--jira-url", config.JIRA_URL],
                "env": {
                    "JIRA_URL": config.JIRA_URL,
                    "JIRA_USERNAME": config.JIRA_USERNAME,
                    "JIRA_API_TOKEN": config.JIRA_API_TOKEN,
                },
            },
            "jibot-tools": custom_tools_server,
        },
        max_turns=10,
        permission_mode="bypassPermissions",
    )

    result_text = ""
    async with ClaudeSDKClient(options=options) as client:
        await client.query(full_prompt)
        async for message in client.receive_response():
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        result_text += block.text

    return result_text


async def run_agent_confirm(entries_json: str, slack_user_id: str, jira_account_id: str = "", slack_channel_id: str = "") -> str:
    """Run the agent to actually log the confirmed worklogs."""
    context = f"Slack user ID: {slack_user_id}"
    if jira_account_id:
        context += f"\nJira account ID: {jira_account_id}"
    if slack_channel_id:
        context += f"\nSlack channel ID: {slack_channel_id}"

    prompt = (
        f"{context}\n\n"
        f"The user has CONFIRMED the following time entries. "
        f"Please log each one using log_jira_worklog now:\n{entries_json}"
    )

    options = ClaudeAgentOptions(
        system_prompt=AGENT_SYSTEM_PROMPT,
        mcp_servers={
            "jira": {
                "command": "uvx",
                "args": ["mcp-atlassian", "--jira-url", config.JIRA_URL],
                "env": {
                    "JIRA_URL": config.JIRA_URL,
                    "JIRA_USERNAME": config.JIRA_USERNAME,
                    "JIRA_API_TOKEN": config.JIRA_API_TOKEN,
                },
            },
            "jibot-tools": custom_tools_server,
        },
        max_turns=10,
        permission_mode="bypassPermissions",
    )

    result_text = ""
    async with ClaudeSDKClient(options=options) as client:
        await client.query(prompt)
        async for message in client.receive_response():
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        result_text += block.text

    return result_text
