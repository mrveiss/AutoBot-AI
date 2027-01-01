---
type: refactor
scope: config
issue: 23734
---
AUTOBOT_REDIS_ENABLED is retired: Redis is a required service. Remove the key from .env; a leftover value is warned about and ignored.
