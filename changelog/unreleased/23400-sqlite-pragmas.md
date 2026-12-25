---
type: refactor
scope: backend
issue: 23400
---
Every production SQLite connection now either takes the one canonical pragma set or records beside the call why it stays on SQLite's defaults, and a repo guard fails a new one that does neither. The project state database, the SLM agent's event buffer, the monitoring metrics database and the conversation-files schema version read now use the canonical set through the new `connect_sqlite` opener, which turns on write-ahead logging and `synchronous = NORMAL` (a power loss can lose the last commits of these) and, for the project state database, foreign key enforcement. The secrets store, the trust audit log, databases that the node backup copies as a single file, and databases AutoBot does not own are unchanged and marked with the reason.
