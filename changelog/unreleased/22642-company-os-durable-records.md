---
type: fix
scope: backend
issue: 22642
pr: 23631
---
A disposed project's code-source removal is a durable outbox entry drained after commit with retry; a human hire records its budget provisioning as that human; the budget-refusal record is de-duplicated atomically in the database.
