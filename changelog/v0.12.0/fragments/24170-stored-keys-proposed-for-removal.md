---
type: fix
scope: backend
issue: 24170
---
Private keys that connectors put into the knowledge base earlier are found when the backend starts, and their removal is proposed under Approvals. The request names the sources, never the content, and nothing is removed before an administrator approves it. From now on no connector stores a private key: a source that holds one is left out and counted, and a key pasted into a longer text is masked.
