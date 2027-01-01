---
type: fix
scope: approvals
issue: 23882
---
A decision made on an approval page now says which version of the request was read. If the request changed in the meantime, the page shows the new content, says so, and waits for it to be read before it can be decided. If a decision needs a version the page does not have, the page asks to be reloaded. The company dashboard sends requests that run an action, are destructive, or changed to the approvals inbox instead of approving them from the card.
Each request's full content can be opened on the page, and a request that runs an action or destroys something can be approved only after it was opened.
The company approvals page offers approve and reject, the two decisions a company approval can take. The note says how many characters are left, and when it is full. The history lists the decided requests with their decision and the note.
