---
type: fix
scope: security
issue: 23919
---
The `/permissions` routes that changed permission rules and the mode are removed: change the rules file and restart. The read-only routes stay, and admin status comes from the signed-in user. Base ask rules cannot be removed.
