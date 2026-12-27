---
type: fix
scope: security
issue: 23919
---
The `/permissions` routes that changed permission rules and the mode are removed. Rules are changed in the rules file, and the mode by the service setting `AUTOBOT_PERMISSION_MODE`; both take effect after a restart. The read-only routes stay, and admin status comes from the signed-in user. Base ask rules cannot be removed.
