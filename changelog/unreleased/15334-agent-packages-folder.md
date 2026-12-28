---
type: security
scope: slm
issue: 15334
---
The SLM keeps the code packages for its agents in its own data directory and no longer in the shared temporary folder. It keeps the newest three (`SLM_CODE_PACKAGES_KEPT`) and any that was handed out in the last half hour, and a package is served only when it is complete.
