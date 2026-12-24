---
type: fix
scope: config
issue: 18843
---
A configuration file that cannot be loaded is no longer skipped with a log line that does not name it. The error names the file and, for a file nested too deeply, the key path, and system health reports the backend as degraded with the file's name until it loads.
