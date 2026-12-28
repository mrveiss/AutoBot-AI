---
type: security
scope: backend
issue: 22348
---
A client can no longer switch off age-based retention for a knowledge fact. Only the connectors, the Claude-memory importer and the restore of a backup can write facts that retention keeps for ever.
