---
type: refactor
scope: backend
issue: 23400
---
Every production SQLite connection now either takes the one canonical pragma set or records beside the call why it stays on SQLite's defaults, and a repo guard fails a new one that does neither. The monitoring metrics database and the conversation-files schema version read now use the canonical set through the new `connect_sqlite` opener; for the metrics database that turns on write-ahead logging and `synchronous = NORMAL`, so a power loss can lose its last samples. The secrets store, the trust audit log, the project state database (it holds the operator-set phase), databases that the node backup copies as a single file, and databases AutoBot does not own are unchanged and marked with the reason.
