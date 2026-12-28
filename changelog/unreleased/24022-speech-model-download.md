---
type: feat
scope: voice
issue: 24022
---
An administrator can download a language's speech model from the SLM's speech recognition page, and stop and continue the download. The page shows size, licence, free disk space and progress. Nothing is downloaded by an install, an update or a start. On a bare-metal install, run the installer again and restart the backend (`systemctl restart autobot-backend`) so that it may write its model cache.
