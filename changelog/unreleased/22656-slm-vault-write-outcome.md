---
type: fix
scope: slm
issue: 22656
---
Setting, replacing and deleting a secret in the SLM vault leaves an attempt entry and then a finished entry in the audit trail, which says whether the change was committed, failed, or was sent to the database and never confirmed. An attempt without a finished entry counts as unconfirmed. Where a copy outside the vault is already gone, only a finished entry is written.
