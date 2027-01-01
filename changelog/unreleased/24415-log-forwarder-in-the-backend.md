---
type: fix
scope: system
issue: 24415
---
Log forwarding can now run. The forwarder is part of the backend, so the settings screen and auto-start work instead of failing silently. Nothing is forwarded until an administrator saves an enabled destination and starts it. HTTP destinations follow the egress policy: public addresses, private ones only with `AUTOBOT_CONNECTOR_PRIVATE_NETWORK_EGRESS`, never loopback. A file destination writes only below the log directory's `forwarded/` folder. Credentials are masked in forwarded lines and API answers carry no part of a stored key. Only one backend worker process forwards, so no line is sent twice. The command line moved to `python -m services.log_forwarding.cli` in the backend's directory; it verifies TLS certificates unless told not to, and the script under `autobot-infrastructure` is gone. Destinations saved by that script are not read automatically: copy its `log_forwarding.json` to the data directory.
