---
type: fix
scope: security
issue: 22474
---
An administrator's chat can use the admin-only tools served in-process (git, HTTP client, Prometheus, the thinking tools) and the filesystem tools. Each call is checked against the role the account holds at that moment and is recorded with the user. The database tools, the browser bridge and desktop input stay closed to chat, also with authentication off; the raw data tools keep their limits; and with the HTTP client a chat reaches only public addresses. With authentication off there is no account to check. The tool list the assistant works from now loads, and tool names that differ from their route names are mapped to them. With authentication off, a request that carries another kind of Bearer token is refused by the HTTP client. An installation without a run-token secret has no HTTP client in chat. File writes through the filesystem tools now replace the file in one step, and reading several files at once is limited to 10 MiB in total. An external MCP server is no longer stopped from starting threads on a busy account, or after 30 seconds of CPU use.
