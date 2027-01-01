---
type: fix
scope: slm
issue: 21849
---
The SLM console no longer shows a failed request as an empty answer, or a change that worked as failed because the list could not be read again afterwards. Live provisioning output works again (the socket now sends the sign-in), and after a dropped connection the log is read on from where it was, not appended again; the previous run no longer shows as the new one. Applying updates from a node's panel works. Reads that finish after a reset or a removal are ignored, and a sign-out clears the provisioning run and the fleet list. A provisioning run that ends before the live connection opens no longer stays shown as running. The node form no longer offers an SSH key input the server never read. Registration refuses a node id that could leave its folder in a path.
