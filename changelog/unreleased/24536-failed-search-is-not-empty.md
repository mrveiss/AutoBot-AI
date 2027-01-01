---
type: fix
scope: backend
issue: 24536
---
A knowledge or documentation search that fails no longer looks like one that found nothing. When other sources have results the answer is marked as partial; otherwise the search reports an error. A documentation index that failed its set-up is retried in the background.
