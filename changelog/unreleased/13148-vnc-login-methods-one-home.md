---
type: refactor
scope: infrastructure
issue: 13148
---
Every place that starts a VNC server takes the allowed login methods from one setting, `AUTOBOT_VNC_SECURITY_TYPES`. A list that would let someone in without a password is refused. The repair script for the desktop now also offers the encrypted method, as the others do.
