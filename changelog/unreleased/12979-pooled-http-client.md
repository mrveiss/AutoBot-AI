---
type: perf
scope: http
issue: 12979
---
The remaining equivalent per-request HTTP sessions now use the shared pooled client, and every raw session that stays states its reason, enforced by one repository-wide inventory. The log aggregator sends the entries of its monitoring threads again, and the log, process and compose checks that had lost the letter of their `-f` option have it back.
