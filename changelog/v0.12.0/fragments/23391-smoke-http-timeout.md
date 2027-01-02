---
type: fix
scope: ci
issue: 23391
---
The Docker smoke probes no longer hang for hours on one unanswered request. fe_http, fe_ctype and fe_ok pass an env-backed timeout and try count (SMOKE_HTTP_TIMEOUT_S, SMOKE_HTTP_TRIES) to wget, the SLM autobot_users step has a timeout, and a failed or cancelled run prints container status and the SLM and database logs.
