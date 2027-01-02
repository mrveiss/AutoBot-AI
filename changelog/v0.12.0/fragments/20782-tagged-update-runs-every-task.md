---
type: fix
scope: ansible
issue: 20782
---
An update limited with `--tags` now runs every task of the chosen part. Before, the tasks in included files were skipped without a message, and the run could unpack archives left over from an earlier update. Such a run also no longer marks a node as fully up to date, and a firewall reset limited to its tag puts the rules back. The updater now refuses a branch that is not allowed before it switches its copy of the code to it, and it stops when an archive cannot be built instead of going on with an empty one.
