---
type: fix
scope: backend
issue: 23871
---
Two processes that open the same SQLite store for the first time at the same moment no longer fail with "database is locked": the switch to write-ahead logging is retried for up to `AUTOBOT_SQLITE_JOURNAL_RETRY_MS` (2 seconds by default). A lock that lasts longer, and any other error, is still reported.
