---
type: fix
scope: backend
issue: 24246
---
An incremental Slack run reads an older message again when it was edited or newly answered within `AUTOBOT_SLACK_LOOKBACK_DAYS` days (default 7). The Jira query asks for a relative span, so that the account's time zone no longer matters.
