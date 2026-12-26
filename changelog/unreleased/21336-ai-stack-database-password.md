---
type: fix
scope: ansible
issue: 21336
---
The AI Stack gets the user database's password again. It was read from a credentials file that every update renames, so its env file had no password, the update reported success, and every provider key from the vault was refused. The password is now read from the current file, and a deploy or update stops with a message when none is found. An AI Stack on a node of its own now gets the password and the address of the backend's node, but PostgreSQL there does not accept its connection yet (#23924). A run for selected nodes that has such an AI Stack must include the backend's node. `provision-backend-db-single-box.yml` writes the current file too; a second run after an update used to give the database a new password. For a database without a password, set `ai_postgres_password_required: false`.
