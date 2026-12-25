---
type: fix
scope: install
issue: 23661
---
Every backend install path now installs the optional media libraries (`requirements-media.txt`: audio decoding and speaker separation). On servers this is a step of its own: when it fails, the install or update continues and the next update tries again. A role sync shows the failure in the admin panel, also when the sync takes longer than one request (before, a sync over 30 seconds was shown as failed); Update All writes it to the update log and its report. In the Docker image the libraries are part of the build. Speech recognition's own library (`transformers`) moved to the required backend packages, so it is present on every host.
