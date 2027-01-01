---
type: fix
scope: backend
issue: 24531
breaking: false
---
A workflow run with the collaborative strategy now starts a task only after the tasks it depends on have completed, whether the planner or the request chose it. With the collaborative and pipeline strategies a task whose prerequisite did not complete is not run and its result says so, and dependencies that no order can satisfy end the run with a clear failure before anything starts.
