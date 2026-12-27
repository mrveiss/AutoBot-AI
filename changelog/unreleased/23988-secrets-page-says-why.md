---
type: fix
scope: slm-frontend
issue: 23988
---
The server manager's Secrets page now says why an action was refused and what to do next: the key already exists, it cannot be changed on this page, it no longer exists, someone else changed it at the same moment, or no node uses it. Before, a refusal showed only a general text. When the server does not answer, the page says that the action may still be running. The code source window shows the server's reason without the technical status line.
