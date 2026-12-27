---
type: fix
scope: security
issue: 23919
---
The `/permissions` routes that changed permission rules and the mode are removed. Own rules go into the file named by `AUTOBOT_PERMISSION_RULES_FILE`, and the mode is set by `AUTOBOT_PERMISSION_MODE`; both take effect after a restart. The base rules file belongs to AutoBot: an update replaces it and keeps a copy of the old one beside it. The read-only routes stay, and admin status comes from the signed-in user. Base ask rules cannot be removed.
