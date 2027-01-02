---
type: refactor
scope: config
issue: 23734
breaking: true
---
AUTOBOT_REDIS_ENABLED, memory.redis.enabled and redis.enabled are retired: Redis is a required service, and a leftover value is warned about and ignored. Make sure Redis is running and remove these keys from .env, config.yaml and settings.json.
