---
type: refactor
scope: frontend
issue: 23422
---
Components and composables that shared a name across the frontend trees now have one definition or a name that says what differs. The `@autobot/terminal` plugin exports `useSshWebSocket` and `useSshTerminalStore` instead of `useWebSocket` and `useTerminalStore`.
