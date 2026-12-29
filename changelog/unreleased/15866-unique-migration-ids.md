---
type: fix
scope: ci
issue: 15866
---
A branch whose database migration has the same number as one already on `main` now fails its own checks, instead of breaking migrations for everyone after the merge.
