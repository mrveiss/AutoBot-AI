---
type: fix
scope: slm
issue: 16025
---
Each SLM role is now described in one place, its manifest: what is synced and where, its services, health check and ports. Updating the SLM agent from the maintenance page restarts the service it really runs as; before, the SLM restarted one that no longer exists. Releasing a role in a blue-green deployment now also stops the services of Celery, the scheduler, ChromaDB, the browser and TTS workers, and leaves a service alone that another role shares, such as nginx, or that another role of the same node still needs, such as Ollama.
