---
type: fix
scope: config
issue: 24268
---
The shell and the Ansible inventory now judge Redis database numbers and ports as the backend does: a number the shell cannot read refuses every `AUTOBOT_REDIS_DB_*` override, an unusable Redis port is refused with a message, and the browser guard ports accept 0 to 65535. With only `backend_llm_endpoint` set, `backend.env` names that one model server, and a custom certificate folder is set through `autobot_tls_remote_cert_dir`. `enable-tls.yml` now refuses `-e tls_cert_dir`.
