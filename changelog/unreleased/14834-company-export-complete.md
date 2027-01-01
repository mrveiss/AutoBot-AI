---
type: fix
scope: llc
issue: 14834
---
Exporting a company works again. The export asked the database for a column that does not exist, so it failed as a whole.

An exported company now keeps its org chart: who reports to whom, and each agent's role, title and capabilities. Work items keep their labels and the actions they need approval for. Older export files still import.

Secrets nested inside an agent's adapter settings, and secrets in the environment settings of routines and projects, are written as `{{NAME}}` placeholders.
