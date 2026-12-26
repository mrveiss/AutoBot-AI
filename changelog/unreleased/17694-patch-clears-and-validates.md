---
type: fix
scope: company-os
issue: 17694
---
Editing a portfolio, program, project or sprint: a field sent as `null` is now cleared, so a project's target date can be removed, and an unknown status is refused with a clear message instead of a server error. Editing a sprint works again; it had failed with a server error on every request.
