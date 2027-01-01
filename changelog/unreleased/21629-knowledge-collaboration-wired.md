---
type: fix
scope: frontend
issue: 21629
---
The knowledge collaboration client now has a caller (sharing an entry), and its requests go to the routes under the API base; before, most of its paths lacked the base and would not have reached the server.
