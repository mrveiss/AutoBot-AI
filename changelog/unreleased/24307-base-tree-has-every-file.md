---
type: fix
scope: ci
issue: 24307
---
The checks that compare a pull request with its base see every file of the base again, also those an update does not ship.
