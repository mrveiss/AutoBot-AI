---
type: fix
scope: infra
issue: 24442
---
A Docker install now passes live connections through its proxy on every API path, not only on two of them,
so the voice socket can be opened. The voice socket may also stay quiet without being cut.
