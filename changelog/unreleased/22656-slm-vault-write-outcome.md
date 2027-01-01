---
type: fix
scope: slm
issue: 22656
---
Every SLM vault write now leaves an attempt entry and a finished entry in the audit trail. The finished entry says whether the change was committed, failed, or ended unknown because the connection was lost during the commit. An attempt without one counts as unconfirmed.
