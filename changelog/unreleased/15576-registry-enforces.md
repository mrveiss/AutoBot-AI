---
type: fix
scope: config
issue: 15576
---
A port setting that no port can have, such as `AUTOBOT_BACKEND_PORT=70000`, is refused with a warning and the default is used. Closed lists of values declared for a setting are enforced in the same way.
