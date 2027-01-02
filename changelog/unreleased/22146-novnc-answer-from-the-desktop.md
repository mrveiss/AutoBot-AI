---
type: fix
scope: backend
issue: 22146
---
Advanced Control no longer looks for noVNC on the machine the backend runs on. Its capabilities, health and status ask the one VNC desktop of the fleet, and say "unknown" when the fleet's registry cannot be read. The SLM shows that as "Unknown".
