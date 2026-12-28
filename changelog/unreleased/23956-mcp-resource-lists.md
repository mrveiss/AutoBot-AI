---
type: fix
scope: mcp
issue: 23956
---
The MCP resource viewer can open what it lists. A folder shows its entries, and commits and branches of the repository open, also when a branch name contains a slash. A branch that is checked out in a second worktree is listed under its own name. The address of a git resource is checked before it is used.
