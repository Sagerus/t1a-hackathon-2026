# Tests

Unit tests for Jibot. No external services required — all network calls and heavy dependencies are mocked.

## Run

```bash
pytest tests/ -v
```

## Structure

| File | What it tests |
|------|---------------|
| `test_db.py` | SQLite CRUD — `init_db`, `upsert_user`, `get_user`, `update_user_reminder`, `update_user_calendar`, `delete_user`, `get_all_users` |
| `test_handlers_utils.py` | `_extract_email` (Slack mailto parsing), conversation history TTL/trim, `_handle_register`, `_handle_reminder` (time validation) |
| `test_reminder_utils.py` | Formatting helpers — `_fmt_hours`, `_fmt_duration`, `_format_date` |
| `conftest.py` | Sets required env vars and mocks external modules (`agent`, `scheduler`, `claude_agent_sdk`, `tools`) before import |
