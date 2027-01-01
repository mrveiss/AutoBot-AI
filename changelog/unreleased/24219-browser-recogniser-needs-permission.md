---
type: feat
scope: voice
issue: 24219
---
The browser's own speech recogniser is used only where an administrator has allowed it, with a new switch on the SLM's speech recognition page. It is off by default, on existing installations too: users who had switched the browser's recognition on keep their setting, but it has no effect until it is allowed.
