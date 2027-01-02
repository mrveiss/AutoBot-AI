---
type: fix
scope: plugins
issue: 18023
---

The image and video generation plugins no longer discard an error from unregistering their tool: it is logged with the plugin's name and listed under `cleanup_failures` in the plugin load report.
