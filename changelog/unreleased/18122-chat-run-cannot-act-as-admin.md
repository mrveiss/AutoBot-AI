---
type: fix
scope: security
issue: 18122
---
A chat or agent run working for an administrator can no longer file a knowledge wipe proposal in their name. On the raw Redis tools it now has a plain user's limits, and a key scan needs a pattern inside them. The knowledge tools keep the administrator's read-all only for a verified direct sign-in. With authentication disabled, the knowledge MCP routes show the scoped view.
A delete that a person approved still runs from an administrator's chat.
