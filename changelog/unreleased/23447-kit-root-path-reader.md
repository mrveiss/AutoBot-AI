---
type: fix
scope: frontend
issue: 23447
---
A VNC client path override written without a leading slash, such as `vnc.html`, no longer produces a broken noVNC URL in the main app or the SLM admin app. Both now read it through one shared helper that keeps exactly one leading slash, the same rule the backend uses.
