---
type: fix
scope: config
issue: 17855
---
Admin WebSocket authentication (`AUTOBOT_REQUIRE_WS_AUTH`) and the chat approval gate (`AUTOBOT_CHAT_APPROVAL_GATE`) now stay on when the variable is unset, blank, `on` or mistyped; only `0`, `false`, `no` or `off` turns them off. Before, `on`, a blank value or a typo switched both off, and `true` also switched off WebSocket authentication. A mistyped `AUTOBOT_GUARD_*` flag no longer switches its agent-loop guard off. Several opt-in flags now also accept `on`. Token estimates for text without native counts use the shared estimate, which no longer undercounts Chinese and Japanese as heavily. In firewall escalate mode, escalated tool, MCP, knowledge, web-page extraction and optimized RAG results are now withheld as blocked ones are, so an escalated page is no longer extracted from or ingested by `/extract`. `AUTOBOT_FIREWALL_ESCALATE` and `AUTOBOT_DOCKER_USE_POOL` now accept `1` and `yes` as well as `on`. A parallel tool call whose output the firewall withholds is no longer retried, so the tool is not run again.
