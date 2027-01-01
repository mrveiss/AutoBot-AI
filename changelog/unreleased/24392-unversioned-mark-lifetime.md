---
type: fix
scope: knowledge
issue: 24392
---
A web crawler start page that changed after a run was cut off is no longer skipped for up to a day. A page without a version is left out only by the run that resumes a cut-off one, and only for `AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS` (2 hours by default). After a run that ended with an error, every start page is read again.
