---
type: chore
scope: backend
issue: 22178
---
The test that checks the MCP bridges and the password-change limit let requests through without Redis no longer depends on which tests ran before it.
