---
type: refactor
scope: config
issue: 19487
---
The service port guard now also covers the Linux NPU worker port (8081) and the noVNC port (6080). The SLM's default VNC port and the NPU worker start command follow the configured ports. `deploy-native.sh` now writes and checks the NPU worker's own host instead of the AI stack's.
