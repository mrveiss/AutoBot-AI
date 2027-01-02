---
type: fix
scope: security
issue: 23759
---
A configured user whose name holds a dot can change the password and keep it: the new hash is saved in that user's own entry, not under a piece of the name that a restart ignored. A cloud provider name or LLM setting key with a dot is stored under its own key too. The timeouts set for an environment whose name holds a dot are now found, instead of the base timeouts being used without a message.
