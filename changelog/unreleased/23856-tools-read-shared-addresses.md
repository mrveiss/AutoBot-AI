---
type: fix
scope: infrastructure
issue: 23856
---
The log viewer tools, `port_forwarder.py` and `test_chat_debug.py` use the configured backend and log viewer addresses. Seven scripts stated their own, so on an install with another host or port they talked to the wrong place. `seq_auth_setup.py` no longer ignores `--seq-url` and `--username`, and both Seq setup tools find their query files again. It offers a password reset only for a Seq on the same machine, and `port_forwarder.py` refuses to forward to itself. The Seq tools send a password or API key only over https or to this machine, so `--seq-url` and `AUTOBOT_LOG_VIEWER_URL` must be https for a Seq on another host. The tools that ask the backend or the frontend over https accept a certificate from the deployment's own CA, also when only `.env` names it.
