---
type: fix
scope: system
issue: 24380
---
Reloading the prompts re-reads the prompt files in every backend worker. Before, it reloaded nothing and answered "success". A file that does not load is answered as a failure and the previous prompts stay in use; a reload that other workers do not confirm is answered as a failure too.
