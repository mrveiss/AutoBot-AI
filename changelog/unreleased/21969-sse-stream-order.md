---
type: fix
scope: backend
issue: 21969
---
The A2A task stream now closes its subscription when the client leaves after the first frame, and both event streams have order and cleanup tests.
