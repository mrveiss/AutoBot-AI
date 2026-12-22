---
type: feat
scope: backend
issue: 23456
---
An admin can now propose purging the log lines that recorded environment-override values before #23427, and a person approves it in the Approvals inbox. Approving rewrites each `*.log` and `*.log.N` file in the backend's log directory atomically, dropping only lines in the old `Applied environment override: <VAR> = <value>` format (and continuation lines of a multi-line value). The live log keeps logging without a restart. The audit trail and the approval record file names, line counts, approver and time, never log content. Rotating the exposed credential stays a manual step, recorded as a comment on the approval. `*.gz` archives and `backup/` copies are listed in the proposal but not purged (#23494).
