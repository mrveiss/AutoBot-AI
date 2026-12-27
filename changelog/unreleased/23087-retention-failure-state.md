---
type: fix
scope: retention
issue: 23087
---
A chat, file or audit-log retention run that ends in errors is now recorded as a failed task, as knowledge retention already was. Before, it finished as a success and the errors were only in the log.
