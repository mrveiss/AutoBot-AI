---
type: fix
scope: security
issue: 23920
---
Permission deny and ask rules now match the command a line runs, not only its text: another path, a wrapper such as `sudo`, another option order, a substitution or `sh -c` no longer avoids a rule. A command that cannot be read asks for approval. The root and system-folder rules no longer refuse removing a folder inside the temporary folders or the session workspaces.
