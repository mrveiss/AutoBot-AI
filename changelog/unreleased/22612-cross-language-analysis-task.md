---
type: fix
scope: backend
issue: 22612
---
The cross-language analysis no longer runs inside its request and ends in a 504. `POST /cross-language/analyze` returns a task id at once, `GET /cross-language/status/{task_id}` reports running, completed, failed or unknown, a second start for the same source returns the running task, and the last successful result is read the same way by every API worker. It runs on the Celery `analytics` queue. When a ChromaDB or embedding step fails, the other findings are kept and the result says that the semantic comparison is incomplete. The read routes answer 503 when the stored result cannot be read, and the panel says which list it could not read. The summary route names a last run that failed or did not finish, and the panel says so above an earlier result. The panel keeps following a run through a status outage of several minutes, and then says that the state is not known.
