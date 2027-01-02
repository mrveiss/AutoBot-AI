---
type: fix
scope: backend
issue: 22612
---
The cross-language analysis no longer runs inside its request and ends in a 504. `POST /cross-language/analyze` returns a task id at once, `GET /cross-language/status/{task_id}` reports running, completed, failed or unknown, a second start for the same source returns the running task, and the last successful result is read the same way by every API worker. It runs on the Celery `analytics` queue.
