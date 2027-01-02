---
type: fix
scope: slm
issue: 24560
---
The list of AutoBot users in the SLM's user settings no longer answers with an error on installs where the SLM and the backend have database roles of their own. After each database migration an update now gives the SLM's role its rights on the user, role and team tables (`python -m migrations.slm_access`), and names a right it could not give, or a role that does not exist. The role is the inventory's `db_user`, `slm_app` by default. A user whose stored record cannot be read no longer hides the others: the page says how many are missing. A database that cannot be used answers 503 with a readable text, on the changes to users and teams too; a missing user or team stays 404.
