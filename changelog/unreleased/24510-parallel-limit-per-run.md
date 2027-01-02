---
type: fix
scope: backend
issue: 24510
breaking: false
---
The parallel-task limit sent with `POST /orchestrator/workflow/execute` now applies to that run only, and the status keeps showing the configured limit instead of the last request's number. A limit above the configured one is lowered to it, and the answer's `details.max_parallel_tasks` states the limit used; a request without one uses the configured limit; a limit below 1 is refused. A parallel workflow with more ready tasks than the limit now runs all of them; the surplus was dropped before.
