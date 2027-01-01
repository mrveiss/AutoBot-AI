---
type: security
scope: mcp
issue: 22437
---
An MCP client token records the account that minted it, and a code tool checks the person who minted the token at each call. Minting a token with the code scope needs an AutoBot account, and a code token that does not name one as its minter is marked in the token list as one to create again.
