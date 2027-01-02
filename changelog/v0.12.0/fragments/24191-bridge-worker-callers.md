---
type: fix
scope: mcp
issue: 24191
---
Desktop and browser tools work in their own worker process again. The backend passes on who is calling and what the tool needs to know (who controls the desktop, the desktop's state, the browser's rate limit), so the worker needs no Redis settings. Recording by the VNC proxy is open in #24191.
