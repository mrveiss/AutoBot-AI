---
type: fix
scope: config
issue: 19772
---
The CA certificate and key follow `AUTOBOT_TLS_CERT_DIR` unless they are set themselves. A node's TLS directory has one override, the inventory variable `autobot_tls_remote_cert_dir`: playbooks no longer read `AUTOBOT_TLS_REMOTE_CERT_DIR`, and the backend now receives it. The fallback model server and embedding model of the backend are defined once (#19774, #19876).
