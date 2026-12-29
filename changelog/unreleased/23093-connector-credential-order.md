---
type: fix
scope: connectors
issue: 23093
---
A connector's record is now saved before its credential is stored, and is put back if storing the credential fails, so a failed save changes nothing and can be repeated. A delete can no longer fall between the two writes, and a failed connection test on create no longer removes a stored credential. The connector list no longer takes other stored entries, such as a running sync, for a connector.
