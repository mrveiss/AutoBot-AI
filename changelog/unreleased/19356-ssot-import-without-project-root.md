---
type: fix
scope: backend
issue: 19356
---
The settings can now be imported where no project root can be determined, for example in a container that holds only its config directory. They look for `.env` under the install root in that case and log one warning naming `AUTOBOT_PROJECT_ROOT`. An `AUTOBOT_PROJECT_ROOT` that names a different checkout is still refused.
