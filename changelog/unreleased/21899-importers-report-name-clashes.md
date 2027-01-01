---
type: fix
scope: backend
issue: 21899
---
Importing old secrets no longer stops, or stores a second copy, when old entries share one name in one vault. Entries that differ are left as they are and reported by id for a person to decide; identical ones are kept once and the rest reported. The expiry date is carried over.
