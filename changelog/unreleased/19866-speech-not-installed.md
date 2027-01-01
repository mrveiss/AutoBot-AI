---
type: fix
scope: voice
issue: 19866
---
A Docker install, which runs no speech worker, now says that speech output is not installed, to the user, in the startup log and in the health answer, instead of calling itself and reporting a passing outage. A blank `AUTOBOT_TTS_WORKER_HOST` now means there is no speech worker. An install that names its worker, and native and fleet installs, are unchanged.
