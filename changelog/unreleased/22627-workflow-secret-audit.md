---
type: security
scope: secrets
issue: 22627
breaking: true
---
Creating, changing and deleting a workflow secret is recorded in the audit trail with the name, the person and the result, never the value, and is refused when it cannot be recorded first. A workflow secret is used and changed only by the person who stored it. Storing a second unexpired secret of the same name for the same workflow, or a second one for all workflows, is refused; deleting a name removes every secret of that name that the person stored.

**Upgrading:** A workflow secret without a recorded owner must be stored again by the workflow's owner.
