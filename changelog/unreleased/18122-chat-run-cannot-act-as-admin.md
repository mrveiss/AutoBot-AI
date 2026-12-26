---
type: fix
scope: security
issue: 18122
---
A chat or agent run working for an administrator can no longer file a knowledge wipe proposal in their name, or read the knowledge database through the raw Redis tools. The knowledge tools keep the administrator's read-all only for a verified direct sign-in.
