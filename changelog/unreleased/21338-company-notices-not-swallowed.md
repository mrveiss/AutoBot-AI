---
type: fix
scope: frontend
issue: 21338
---
A Company OS warning is no longer hidden by an earlier one that is about something else. A warning for one company used to be dropped when another company had shown the same kind within 30 seconds, and the warning that an agent's recovery could not be filed was dropped after a plain missed heartbeat of the same agent.
