---
type: fix
scope: backend
issue: 23906
---
Deleting a transcriber project now removes the audio of its recordings, as deleting one recording does. A file that cannot be removed no longer stops the delete: it is logged and kept in the store's `files_to_remove` table.
