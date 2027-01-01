---
type: fix
scope: slm
issue: 21849
---
The SLM console no longer shows a failed request as an empty answer, or a change that worked as failed because the list could not be read again afterwards. Live provisioning output works again (the socket now sends the sign-in), and a dropped connection no longer repeats or loses log lines. Applying updates from a node's panel works. Reads that finish after a reset or a removal are ignored. The node form no longer offers an SSH key input the server never read. Registration refuses a node id that could leave its folder in a path.
