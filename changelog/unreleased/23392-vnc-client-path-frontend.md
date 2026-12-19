---
type: fix
scope: frontend
issue: 23392
---
The noVNC client path now comes from one place in the frontend. The SSOT `vncUrl`, `ServiceURLs.VNC_LOCAL`, the default VNC URL builder, the backend-proxy VNC URL and the VNC health-check endpoint all read `VNC_CLIENT_PATH` (env `VITE_VNC_CLIENT_PATH`, default `/vnc.html`) instead of a literal. The path lives in a leaf module re-exported by `@/config/vnc-client`, so `ssot-config` can use it without an import cycle. The desktop loading boundary's `15000` ms literal is now `VNC_LOAD_TIMEOUT_MS` (env `VITE_VNC_LOAD_TIMEOUT_MS`, default 15000), part of #22144.
