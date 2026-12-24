---
type: refactor
scope: shared
issue: 23782
---
Five private "finish this work even if the caller is cancelled" loops are now one helper, finish_through_cancel. A second cancellation no longer lets a session-file replace or an upload write be abandoned while its thread is still writing.
