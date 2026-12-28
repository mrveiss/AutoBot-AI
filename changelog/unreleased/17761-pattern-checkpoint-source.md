---
type: fix
scope: backend
issue: 17761
---
A finished pattern scan is only kept and reused for the source it belongs to. A call that names no source is refused instead of sharing one result between projects.
