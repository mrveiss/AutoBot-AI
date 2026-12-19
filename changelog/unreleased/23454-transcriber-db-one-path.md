---
type: fix
scope: backend
issue: 23454
---
Transcriber uploads are processed again. Before this fix, the backend and the Celery pipeline opened two different transcriber database files. The backend used `data/transcriber/transcriber.db` and Celery a working-directory-relative `data/transcriber.db`, so every uploaded recording stayed `pending` and its task failed with "Recording N not found". Both processes now open the file returned by `transcriber_db_path()`, which is resolved against the SSOT `base_dir`, so neither depends on its working directory. On a deployed system that is the file the backend already used, so no recording or project moves. Moving the store under the SSOT data directory is a separate change that needs approval (#23459).
