---
type: fix
scope: config
issue: 18843
---
A configuration file that cannot be loaded no longer goes unnamed in the log. The error names the file and, for a file nested too deeply, the key path, and system health reports the backend as degraded with the file's name until it loads.
