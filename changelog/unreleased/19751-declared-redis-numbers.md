---
type: fix
scope: redis
issue: 19751
---
A database number in `redis-databases.yaml` that is not an integer from 0 to 15 is refused by every reader, with an error that names the database, instead of being rounded to another database.
