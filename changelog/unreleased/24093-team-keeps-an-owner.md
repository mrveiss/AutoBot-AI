---
type: fix
scope: user-mgmt
issue: 24093
---
Two requests at the same moment can no longer leave a team without an owner. The second one waits for the first and is refused like any other request for the last owner.
