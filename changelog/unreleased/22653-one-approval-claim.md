---
type: refactor
scope: slm
issue: 22653
---
Every SLM change that needs a human approval now claims that approval through one shared client, with the same address check and the same refusal. A cleanup whose approval the backend refuses is closed in the audit trail as denied, and as an error when the backend gives no answer. When the backend refuses the SLM's internal key on one of these calls, the Monitoring page shows it.
