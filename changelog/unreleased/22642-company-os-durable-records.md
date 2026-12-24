---
type: fix
scope: backend
issue: 22642
pr: 23631
---
A disposed project's code-source removal is a durable outbox entry drained after commit with retry; a human hire records its budget provisioning as that human; the budget-refusal record is de-duplicated atomically in the database. A source whose search-index documents could not be removed is kept as cleanup-failed and retried, and a reindex that cannot delete the old documents now fails.
