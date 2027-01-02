---
type: fix
scope: llc
issue: 14834
---
The company export no longer fails on a database column that does not exist. It asked for one, so the export failed as a whole.

A paused or terminated agent arrives paused or terminated, and resuming an imported paused agent works. A terminated or inactive agent arrives with its heartbeat off.

An exported company now keeps its org chart: who reports to whom, and each agent's role, title and capabilities. Work items keep their labels and the actions they need approval for. Older export files still import.

Secrets nested inside an agent's adapter settings, and secrets in the environment settings of routines and projects, are written as `{{NAME}}` placeholders.
