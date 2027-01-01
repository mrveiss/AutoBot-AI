---
type: fix
scope: secrets
issue: 24485
---
A private key, or a password or token with characters such as `../` or `;rm`, can now be saved and changed as a secret. A person whose password holds such characters, or ends in `--`, can sign in, sign up, change or reset it, and use it on a protected share link. The request check no longer applies its patterns to the value of a secret, which is stored encrypted, or to those passwords, which are only hashed or verified; every other field and every other route is checked as before, and the size limit is unchanged.
