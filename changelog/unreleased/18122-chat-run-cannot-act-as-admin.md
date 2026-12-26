---
type: fix
scope: security
issue: 18122
---
A chat or agent run working for an administrator can no longer file a knowledge wipe proposal in their name. Through the raw Redis tools it no longer reaches the databases that hold user content, to read or write, or the slow-command log. The knowledge tools keep the administrator's read-all only for a verified direct sign-in. With authentication disabled, the knowledge MCP routes show the scoped view.
