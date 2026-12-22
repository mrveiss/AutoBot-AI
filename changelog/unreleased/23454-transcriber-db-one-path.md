---
type: fix
scope: backend
issue: 23454
---
Transcriber uploads are processed again. Before this fix, the backend and the Celery pipeline opened two different transcriber database files. The backend used `data/transcriber/transcriber.db` and Celery a working-directory-relative `data/transcriber.db`, so every uploaded recording stayed `pending` and its task failed with "Recording N not found". Both processes now open the file returned by `transcriber_db_path()`, which is resolved against the SSOT `base_dir`, so neither depends on its working directory. On a deployed system that is the file the backend already used, so no recording or project moves. The default store location later moved under the SSOT data directory (#23511); an existing store is never moved automatically, it is only proposed for an approved copy (#23526).

Celery's old, empty `data/transcriber.db` is left in place and is no longer opened. It is inert, and removing it is the owner's decision. A relative `TRANSCRIBER_DATA_DIR` or `AUTOBOT_UPLOAD_DIR` is now resolved against `base_dir` too. On a dev checkout, `base_dir` is the repository root unless `AUTOBOT_BASE_DIR` is set. A checkout that ran the backend from `autobot-backend/` with transcriber data under `autobot-backend/data/transcriber` should therefore set `AUTOBOT_BASE_DIR` to the absolute path of its `autobot-backend/` directory (the one that contains `data/transcriber/`), or it will open a new, empty store.
