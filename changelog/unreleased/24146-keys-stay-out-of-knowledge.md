---
type: fix
scope: backend
issue: 24146
---
The file server connector leaves out files that hold a private key or a keystore, whatever they are called. A link is judged by its target too. A run that left one out still counts as successful, and the next run also reads what changed while this one was running.
