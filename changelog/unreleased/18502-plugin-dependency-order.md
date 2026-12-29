---
type: fix
scope: backend
issue: 18502
---
Plugins now load after the plugins they depend on, whatever order they are found on disk, and unload in reverse. A dependency cycle or a missing dependency refuses only the plugins it affects, with the reason in the log.
