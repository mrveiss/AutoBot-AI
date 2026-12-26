---
type: fix
scope: slm
issue: 23851
---
Backup, restore, replication and status checks ask Redis on the configured port instead of always 6379, and the checks after a restore and on the Redis status page now sign in when Redis has a password. The Redis TLS migration tool also uses the configured ports; on another plain port it used to report that port as closed while leaving it open, and it now stops before the final step if the server's configuration names a different port. Its first step now replaces the plain port line instead of adding a second one, which stopped the final step. If the TLS settings cannot be added, that step now fails and leaves the configuration file as it was.
