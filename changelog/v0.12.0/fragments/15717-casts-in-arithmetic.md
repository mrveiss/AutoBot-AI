---
type: fix
scope: config
issue: 15717
---
A malformed AUTOBOT_WORKSPACE_WS_OUTPUT_CAP_MB or AUTOBOT_TEE_MAX_TOTAL_MB no longer stops a service at import; the default applies. The bare cast guard now sees casts inside arithmetic.
