---
type: security
scope: backend
issue: 14963
---
The terminal and desktop connections are now checked by the group of routes they belong to. A connection added there later is refused without a login, even if its own check is forgotten.
