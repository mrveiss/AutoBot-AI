---
type: refactor
scope: config
issue: 19342
---
Constants that meant one thing now have one home, and a sandbox run without its own timeout follows `AUTOBOT_SANDBOX_TIMEOUT`. A guard stops a new constant name from getting two values.
