---
type: fix
scope: backend
issue: 17161
---
Requests to record a collection's embedding space, to remove a legacy chat transcript and to strip OAuth app credentials from stored bundles are created only by the server. Requests to delete orphaned storage, to remove old copies of the backend secrets file and to strip OAuth app credentials can be approved only by an administrator, and are listed for administrators only. With more than one administrator, approving your own request to remove the old secrets file copies is now refused and the request stays pending.
