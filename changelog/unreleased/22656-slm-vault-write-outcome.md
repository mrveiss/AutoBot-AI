---
type: fix
scope: slm
issue: 22656
---
Setting, replacing and deleting a secret in the SLM vault leaves an attempt entry and then a finished entry in the audit trail, which says whether the change was committed, failed, or was sent to the database and never confirmed. An attempt without a finished entry counts as unconfirmed. Two removals in the main backend are recorded after they happened, with a finished entry only: a scheduled one, and a single sign-on secret that only the main backend held. The second is recorded also when a later step of the same removal fails or the removal is cancelled.
