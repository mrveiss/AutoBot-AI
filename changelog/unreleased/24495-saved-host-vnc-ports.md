---
type: fix
scope: frontend
issue: 24495
---
A saved host now has two VNC ports: the raw VNC (RFB) port the Desktop controls use, and an optional web (noVNC) port the viewer loads (the configured desktop web port when empty). Hosts saved earlier are read as raw port plus the default web port; nothing stored is rewritten. A port outside 1 to 65535 is refused on save.
