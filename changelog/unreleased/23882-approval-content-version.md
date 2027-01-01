---
type: security
scope: backend
issue: 23882
---
An approval now carries `content_version`, and a decision can send it back. If the content or the status changed since it was read, nothing is decided and the answer is 409 with the approval as it is now. The check is part of the write that records the decision, and the second-person rule is judged on that same content.

Decisions on requests that run an action, and on the destructive types (`destructive_action`, `project_disposal`), name the version that was read; without one the answer is 409 and asks to reload the page. This applies to approve and reject, for platform and company approvals, and to request revision for platform approvals. Other requests are still decided without one. A client that decides these has to read `content_version` and send it.

The reason typed with a company decision is now stored as the decider's comment and returned in the decision's answer; a comment on any approval is at most 4000 characters.

A company approval takes only `approved` or `rejected`; any other value is answered 422. `GET /api/llc/approvals` takes `decided=true` (and `limit`) and then lists the latest decided approvals of the company with their comments, newest first.

A decision made on an approval page now says which version of the request was read. If the request changed in the meantime, the page shows the new content, says so, and waits for it to be read before it can be decided. If a decision needs a version the page does not have, the page asks to be reloaded. The company dashboard sends requests that run an action, are destructive, or changed to the approvals inbox instead of approving them from the card.
Each request's full content can be opened on the page, and a request that runs an action or destroys something can be approved only after it was opened.
The company approvals page offers approve and reject, the two decisions a company approval can take. The note says how many characters are left, and when it is full. The history lists the decided requests with their decision and the note.
