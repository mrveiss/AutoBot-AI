---
type: fix
scope: service-registry
issue: 19075
---
The scheduled health check now asks Redis with a PING and the frontend at the address it is really served on, so both are reported healthy when they are. A failed check records its reason and no response time, and the log names an opened breaker once instead of every minute.
