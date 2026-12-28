---
type: refactor
scope: company-os
issue: 21433
---
Company OS: the code that hands a heartbeat run to the agent's adapter is now its own module, separate from the scheduler. Nothing changes for users.
