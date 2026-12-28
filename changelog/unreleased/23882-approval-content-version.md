---
type: security
scope: backend
issue: 23882
---
An approval now carries `content_version`, and a decision can send it back. If the content or the status changed since it was read, nothing is decided and the answer is 409 with the approval as it is now. The check is part of the write that records the decision, and the second-person rule is judged on that same content.

Decisions on requests that run an action, and on the destructive types (`destructive_action`, `project_disposal`), name the version that was read; without one the answer is 409 and asks to reload the page. This applies to approve, reject and request revision, for platform and company approvals. Other requests are still decided without one. A client that decides these has to read `content_version` and send it.
