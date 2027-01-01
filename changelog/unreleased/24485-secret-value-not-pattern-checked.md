---
type: fix
scope: secrets
issue: 24485
---
A private key, or a password or token with characters such as `../` or `;rm`, can now be saved and changed as a secret. The request check no longer applies its patterns to the value of a secret, which is stored encrypted; every other field and every other route is checked as before, and the size limit is unchanged.
