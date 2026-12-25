---
type: fix
scope: docker
issue: 23748
---
With Docker Compose, settings saved in the UI are now kept on a `backend_config` volume that the backend, the worker and the scheduler share. Before, they were in the backend container's own filesystem: recreating it discarded them, the hardened setup lost them at every restart, and the worker never saw them, so the saved speech provider (including "none") did not apply to transcription.

**Upgrading (standard setup):** the volume starts empty, and settings saved in the UI before this update are in the old container. Give every `docker compose` command here the same `--env-file` options as your `up` command (see INSTALL.md); without them compose stops on the required variables. Before updating, copy them out: `docker compose cp autobot-backend:/app/config/settings.json ./settings.json && chmod 600 settings.json`. This also works while the container is stopped. If it answers that the file does not exist in the container, nothing was saved and there is nothing to carry over: skip the rest. On any other error, stop and do not update, or the saved settings are lost. After updating, put them back as the service user and restart both readers: `docker compose exec -T autobot-backend sh -c 'umask 077; cat > /app/config/settings.json' < settings.json`, then `docker compose restart autobot-backend autobot-worker autobot-celery-beat`. The file can hold credentials: delete the copy afterwards. Or save the settings again in the UI, the speech provider first.
