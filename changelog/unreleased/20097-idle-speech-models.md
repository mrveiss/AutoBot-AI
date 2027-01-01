---
type: perf
scope: voice
issue: 20097
---
A local speech recognition model that has not been used for 30 minutes is released from memory, and the next use loads it again. `AUTOBOT_STT_MODEL_IDLE_SECONDS` sets the time; 0 keeps models loaded.
