---
type: fix
scope: security
issue: 23919
---
Base ask rules of the permission system can no longer be removed, like base deny rules.
The `/permissions` routes no longer take an `is_admin` query parameter; admin status comes from the signed-in
user. Rules and modes changed there still do not apply to executed commands.
