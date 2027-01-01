---
type: fix
scope: frontend
issue: 24492
---
The offline page and start files stay stored after the service worker starts, and the two unregistered worker files are gone.
