---
type: refactor
scope: config
issue: 17855
---
On/off settings now read the same words everywhere: `1`, `true`, `yes`, `on` mean on, `0`, `false`, `no`, `off` mean off, and a blank value keeps the default. Check these values before you update: `false`, `no` and `off` now turn the pre-action verifier off (before only `0`); `0`, `no` and `off` now turn SMTP TLS off (before only `false`); `1`, `yes` and `on` now make `AUTOBOT_SKIP_TLS_VERIFY` skip certificate checks (before only `true`) and turn Redis TLS on; `off` now makes `SLM_VERIFY_SSL` skip certificate checks (before only `false`, `0` and `no`); `true`, `yes` and `on` now make `VERIFIER_HARD_BLOCK` refuse an action instead of asking a person (before only `1`); a blank or unreadable `SERVICE_AUTH_ENFORCEMENT_MODE` now enforces. Graph node retries now run on the shared retry mechanism.
