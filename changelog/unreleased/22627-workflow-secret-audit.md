---
type: security
scope: secrets
issue: 22627
---
Creating, changing and deleting a workflow secret is recorded in the audit trail with the name, the person and the result, never the value. A workflow secret is used and changed only by the person who stored it. A workflow secret stored without an owner must be stored again by the workflow's owner. A change or a deletion that cannot be recorded first is refused.
