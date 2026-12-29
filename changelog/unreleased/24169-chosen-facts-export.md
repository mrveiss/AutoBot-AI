---
type: security
scope: knowledge
issue: 24169
---
Exporting chosen facts follows the quarantine rule of exporting all facts: the read of a quarantined fact is written to the audit log, and without that entry the export is refused.
