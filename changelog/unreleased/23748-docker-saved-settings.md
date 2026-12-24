---
type: fix
scope: docker
issue: 23748
---
With Docker Compose, settings saved in the UI are now kept on a `backend_config` volume that the backend, the worker and the scheduler share. Before, they were in the backend container's own filesystem: recreating it discarded them, the hardened setup lost them at every restart, and the worker never saw them, so the saved speech provider (including "none") did not apply to transcription.

**Upgrading:** the volume starts empty. Settings saved in the UI before this update are in the old container; in the standard setup, copy them out before recreating it (`docker cp autobot-backend:/app/config/settings.json .`) and back in afterwards (`docker cp settings.json autobot-backend:/app/config/settings.json`), or save them again, the speech provider first.
