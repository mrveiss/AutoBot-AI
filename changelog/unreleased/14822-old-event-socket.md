---
type: refactor
scope: events
issue: 14822
---
The event socket `/api/ws` is removed: clients receive events on `/api/ws/live`, and the advertised WebSocket URL points there. A command approval is sent with `POST /api/agent-terminal/sessions/{id}/approve`.
