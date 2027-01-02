---
type: fix
scope: backend
issue: 23511
---
The transcriber store (its database, uploads and exports) now defaults to a `transcriber` directory under `AUTOBOT_DATA_DIR`, not inside the code tree. `TRANSCRIBER_DATA_DIR`, `AUTOBOT_TRANSCRIBER_DB_PATH` and `AUTOBOT_UPLOAD_DIR` still win when set.

A store already at the old `data/transcriber` location is never moved or deleted automatically. At startup the backend proposes an approval request to copy it; the old store and its data stay where they are. Approving the request stages a verified copy beside the new location (the database is copied with the sqlite backup API, so rows still only in the write-ahead log come along, and recording paths are rewritten). The copy takes effect at the next backend start, and only while the new location is still unused; if the new location gained data meanwhile, both directories and the staged copy are kept as they are, nothing is proposed again, and an administrator resolves them by hand. A request a human rejected is not raised again, and none is raised while an explicit store location is configured. The warning about an unmoved old store is logged once per process.
