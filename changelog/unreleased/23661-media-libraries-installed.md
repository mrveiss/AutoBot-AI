---
type: fix
scope: install
issue: 23661
---
Every backend install path now installs the optional media libraries (`requirements-media.txt`: audio decoding and speaker separation) on a step of its own. When that step fails, the install or update continues, the update report and the admin panel name the problem, and the next update tries again. Speech recognition's own library (`transformers`) moved to the required backend packages, so it is present on every host.
