---
type: chore
scope: ci
issue: 17812
---
New checks keep the server manager and the main app apart. A new screen or preferences section in the main app that only an administrator can use now fails CI, as do a third web app, a new link from the main app into the server manager, and a server-manager API mounted behind anything but the admin check. What exists today is on a list that can only get shorter. The rule is in `docs/developer/SLM_MAIN_APP_BOUNDARY.md`.
