---
type: fix
scope: approvals
issue: 22655
---
One proposal to move a set of server-management secrets into the vault can be pending at a time, and likewise one to remove the remote copies of a set. A second request for the same set is answered with the one that is already open; another set still gets its own. The same holds for a request to re-seal the single sign-on credentials after a change of the root key: one per root key.
