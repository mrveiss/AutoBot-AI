---
type: fix
scope: ci
issue: 23391
---
A docker smoke step can no longer hang in silence on a container command that never returns. Every docker compose exec in the smoke jobs is bounded by an env-backed timeout (SMOKE_EXEC_TIMEOUT_S), logs what it is about to run, and names the command that expired.
