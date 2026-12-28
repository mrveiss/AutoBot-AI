---
type: fix
scope: backend
issue: 24186
---
The removal of old OAuth credential copies can be proposed only once at a time. A second request is refused and names the proposal that waits or was sent back for a revision.
