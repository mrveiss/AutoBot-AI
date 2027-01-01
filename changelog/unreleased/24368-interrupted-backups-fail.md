---
type: fix
scope: slm
issue: 24368
---
A backup that was interrupted by a restart of the SLM is marked as failed with the reason when the server starts, instead of staying in progress, and can then be deleted.
