---
type: fix
scope: ci
issue: 23452
---
The CI `live` job counts the online self-hosted runners with a dedicated read-only secret, `AUTOBOT_RUNNER_READ_TOKEN` (Administration: read on this repository), instead of the push token, which lacked that permission. Since #23330, every trusted run therefore went fully hosted. A failed count still fails safe to hosted runners. It is now visible as an error annotation and a step-summary entry, which names the secret when it is the one missing, instead of a warning that never reached the annotations.
