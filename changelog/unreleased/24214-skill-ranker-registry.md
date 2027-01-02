---
type: fix
scope: skills
issue: 24214
---
The prompt names fitting skills again: they are ranked from the backend's own skill registry.
Skills are embedded with the backend's own embedding call, in one batch, and only a new or changed skill is embedded again.
