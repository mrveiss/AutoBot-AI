---
type: security
scope: secrets
issue: 22627
breaking: true
---
Creating, changing and deleting a workflow secret is recorded in the audit trail with the name, the person and the result, never the value, and is refused when it cannot be recorded first. A workflow secret is used and changed only by the person who stored it. A run uses the secret stored for its own workflow, else the one stored for all workflows.
Storing a second unexpired secret of the same name for the same workflow, or a second one for all workflows, is refused. An entry that nobody can use (no recorded owner, deleted or expired) is replaced when the workflow's owner, or the person who stored it, stores the name again. Changing or deleting a name that is stored for more than one workflow needs the `workflow_id`; the refusal names the ones you stored it for.

**Upgrading:** Each workflow owner stores the secrets their workflows use. A workflow does not resolve a secret that another person stored, that has no recorded owner or whose recorded owner is not an account id, nor one stored for another workflow. Such a secret must be stored again by the workflow's owner. If the name is still held for that workflow, store the secret without a `workflow_id`: it then serves all workflows of that owner.
