---
type: fix
scope: frontend
issue: 21933
---
A name that every JavaScript object inherits, such as `constructor`, no longer passes for a known key when it arrives from the server or from storage. It could show a missing text on the system status panel, a dot without a colour on the admin console's security page, an empty icon, or a wrong bar in the cost chart. The linter of both frontends now refuses that check.
