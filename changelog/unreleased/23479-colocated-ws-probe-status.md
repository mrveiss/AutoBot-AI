---
type: fix
scope: ci
issue: 23479
---
The Co-located Smoke WebSocket check works again. Its in-container wget probe yielded no status line for the upgrade, so the step read the SLM's 4001 close frame as the HTTP status. The probe now reads the upgrade status with curl from the SLM container, through the frontend nginx. A control handshake to a path only the SPA serves must not read as an upgrade.
