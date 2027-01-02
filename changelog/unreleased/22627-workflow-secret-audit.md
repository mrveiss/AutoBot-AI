---
type: security
scope: secrets
issue: 22627
breaking: true
---
Creating, changing and deleting a workflow secret is recorded in the audit trail with the name, the person and the result, never the value, and is refused when it cannot be recorded first. Workflow secrets follow one ownership rule and are audited.
A second unexpired secret of the same name for the same workflow, or a second one for all workflows, is refused. A deleted or expired entry is set aside unchanged when the workflow's owner, or the person who stored it, stores the name again. Changing or deleting a name that is stored for more than one workflow needs the `workflow_id`; the refusal names the ones you stored it for. Administrators can list the stored workflow secrets, without values, and deactivate one by id.

**Upgrading:** Administrators can review stored entries and their recorded owner. If a run logs an unresolved reference, the workflow's owner stores that secret again.
