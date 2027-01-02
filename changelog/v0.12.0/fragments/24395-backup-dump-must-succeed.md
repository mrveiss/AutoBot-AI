---
type: fix
scope: slm
issue: 24395
---
A backup is no longer shown as completed when the dump itself failed: a PostgreSQL dump that fails or stops half way, and a Redis save that fails or does not end in time, make the backup failed, with the reason. A Redis backup always holds the data of a save made for it, and a short save no longer takes two minutes. The node backup playbook stops in the same cases, and now includes Redis on nodes set up by the redis role. A PostgreSQL dump is readable by its owner only while it is fetched, and a failed nightly dump leaves no unfinished file.
