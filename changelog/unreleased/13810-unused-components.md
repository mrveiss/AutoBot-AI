---
type: refactor
scope: frontend
issue: 13810
---
Removed `HealthBar` and `MCPPromptTemplatePicker` (with `useMCPResources`), which nothing mounted: the SLM fleet's node cards show the same usage bars, and the chat composer's prompt picker and the MCP resource browser do the rest. The transcriber, content reach and knowledge manager design documents name their issues.
