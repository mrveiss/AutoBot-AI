---
type: security
scope: mcp
issue: 22818
---
MCP client token secrets are stored as a digest, and a token that is not in the token list is refused. Older tokens keep working; an administrator can propose on the cleanup page that they are stored the same way, and it is done once the proposal is approved.
