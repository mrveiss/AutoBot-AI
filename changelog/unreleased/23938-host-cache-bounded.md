---
type: fix
scope: ci
issue: 23938
---
CI: the environment cache on a self-hosted CI host no longer fills the disk. Every cache lookup now removes old builds that no job published.
