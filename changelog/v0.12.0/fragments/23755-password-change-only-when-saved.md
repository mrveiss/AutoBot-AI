---
type: fix
scope: security
issue: 23755
---
A password change that cannot be saved no longer takes effect: the old password keeps working, sessions are left as they are, and a later unrelated save does not write the new password hash.
