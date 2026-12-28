---
type: fix
scope: backend
issue: 18998
---
The Celery worker now builds the LLM service, the audit logger and the fact extraction agent off its event loop, so reading their settings from Redis no longer blocks it. They still read the saved settings, not defaults.
