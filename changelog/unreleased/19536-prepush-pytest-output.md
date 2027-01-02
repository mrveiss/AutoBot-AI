---
type: fix
scope: ci
issue: 19536
---
The pre-push hook writes pytest output to a file, so a non-blocking pipe cannot break the run, and shows the traceback or the end of the output when no test is named.
