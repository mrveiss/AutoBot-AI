---
type: fix
scope: config
issue: 19749
---
An environment file that exists but cannot be read is no longer treated as an empty one. The shared `.env` reader now raises, and each caller says so: the env-file validator names the unreadable file (a shared base file included), the drift check reports an error instead of listing every key as missing, the Redis database overrides log an error and use the process environment and the declared numbers, and the SLM admin command stops with the reason.
