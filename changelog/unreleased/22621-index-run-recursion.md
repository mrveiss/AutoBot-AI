---
type: fix
scope: backend
issue: 22621
---
A code index run no longer ends after hours on one very deeply nested file with "maximum recursion depth exceeded". The syntax trees are walked without recursion. A file that still cannot be parsed is logged with its traceback, counted as failed and retried by the next run, while the other files are indexed. A run that does fail now leaves its traceback in the backend log.
