---
type: fix
scope: security
issue: 23649
---
The token detector in the outbound PII pipeline now uses the shared linear-time JWT pattern, which also accepts slightly shorter segments than before.
The email detector there finds the same addresses as before in linear time.
