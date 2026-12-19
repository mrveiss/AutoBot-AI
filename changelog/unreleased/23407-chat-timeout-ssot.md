---
type: fix
scope: chat
issue: 23407
---
`POST /api/chat` no longer fails with a 500 on every call: the injected `ConfigManager` parameter of `send_message` shadowed the SSOT `config`, so `config.chat_timeout` was read from an object that has no such field. The parameter is now `config_manager` and the timeout comes from the SSOT (`AUTOBOT_CHAT_TIMEOUT`); a route-level test guards it.
