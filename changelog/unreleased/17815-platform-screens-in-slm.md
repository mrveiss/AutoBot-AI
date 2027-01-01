---
type: feat
scope: slm
issue: 17815
---
Model Pricing, the sandbox file inspector and the external MCP servers (with their client tokens) moved from the main app to the SLM, under Settings. The old addresses (`/admin/pricing`, `/admin/sandbox`, `/admin/mcp-servers`) send an administrator there. The content source health of `/admin/system-health` is now a panel on the SLM's Monitoring > Backend Health screen (#12637). Along the way: the sandbox tree is read from the response's `tree` field and folders show and open as folders; a price override no longer fails when the cache prices are left empty; a list or status that cannot be read is shown as an error, not as empty.
