---
type: fix
scope: infrastructure
issue: 14836
---
The SLM post-commit hook reads the SLM's address and the agent's port from the node's own configuration. It fails with a message when neither is configured, instead of falling back to a fixed address, and commit subjects with quotes no longer break its notification. When the agent is not running, the hook's direct call to the SLM now carries the internal key, over https or to the same machine only.
