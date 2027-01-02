# AutoBot Disaster Recovery Procedures

**Last Updated**: 2026-10-24
**Related Issue**: [#251](https://github.com/mrveiss/AutoBot-AI/issues/251)
**Classification**: Operations Critical

This document provides disaster recovery procedures for AutoBot's distributed infrastructure.

---

## Recovery Objectives

| Metric | Target | Maximum Acceptable |
|--------|--------|-------------------|
| **RTO** (Recovery Time Objective) | 30 minutes | 2 hours |
| **RPO** (Recovery Point Objective) | 1 hour | 4 hours |

---

## Failure Scenarios

### Scenario 1: Main Backend Failure (<backend-ip>)

**Impact**: Complete API outage, no chat functionality

**Symptoms**:
- Frontend shows connection errors
- Health check fails: `curl http://localhost:8001/api/health`
- VNC desktop unavailable

**Recovery Steps**:

1. **Diagnose the failure**
   ```bash
   # The backend runs as the systemd unit autobot-backend
   sudo systemctl status autobot-backend --no-pager

   # Its logs (startup validation runs before the server starts, so a failed start shows here)
   journalctl -u autobot-backend -n 100 --no-pager
   ```

2. **Restart the service**
   ```bash
   sudo systemctl restart autobot-backend
   ```

3. **Verify recovery**
   ```bash
   curl http://localhost:8001/api/health
   ```

**Estimated Recovery Time**: 5-10 minutes

---

### Scenario 2: Frontend Failure (<frontend-ip>)

**Impact**: No web interface, API still functional

The deployed frontend is a production build served by nginx from the frontend role's
`autobot-frontend/current` directory under the install root (`frontend_dist_dir`), on ports 80 and 443.
It is not a Vite dev server.

**Symptoms**:
- `https://<frontend-ip>/` doesn't load, or loads a blank page
- SSH to the frontend role's machine fails

**Recovery Steps**:

1. **If the machine itself is down**, start or restart it from your hypervisor or cloud console, then continue.

2. **Check nginx**
   ```bash
   ssh autobot@<frontend-ip>
   sudo systemctl status nginx --no-pager
   sudo nginx -t                      # a config error stops a reload
   journalctl -u nginx -n 100 --no-pager
   ```

3. **Restart nginx**
   ```bash
   sudo systemctl restart nginx
   ```

4. **If nginx runs but the page is blank or 404**, the build is missing or broken. Rebuild it through
   the builtin updater: the SLM's **Maintenance → Updates → Code Sync** tab, for the frontend node.
   (**System Updates** on the same page is OS packages, not the AutoBot build.) Don't build by hand on the node.

**Estimated Recovery Time**: 5-15 minutes

---

### Scenario 3: Redis Failure (<database-ip>)

**Impact**: Session loss, knowledge base unavailable, cache miss

**Symptoms**:
- Connection errors in backend logs
- `redis-cli -h <database-ip> ping` fails
- Chat responses very slow or fail

**Recovery Steps**:

1. **Check Redis status**
   ```bash
   ssh autobot@<database-ip>
   sudo systemctl status redis-stack-server
   ```

2. **Restart Redis**
   ```bash
   sudo systemctl restart redis-stack-server
   ```

3. **Verify connectivity**
   ```bash
   redis-cli -h <database-ip> ping
   redis-cli -h <database-ip> INFO
   ```

4. **Restore from backup if data lost**

   Use the SLM: **Backups**, then **Restore** on a completed Redis backup (see
   [What a Redis restore does](#what-a-redis-restore-does)). It works with and without the append-only file.

   By hand, only when the SLM can't do it (it says why), on the Redis node, with a verified snapshot. Ask Redis first
   how it keeps its data, while it still runs:
   ```bash
   redis-cli CONFIG GET dir
   redis-cli CONFIG GET appendonly
   ```
   Replace `<dir>` with the directory from the first command (the redis role configures `/var/lib/redis-stack`):
   ```bash
   sudo systemctl stop redis-stack-server
   # Keep the current data aside, never delete it. Redis 7 keeps the append-only data in the directory appendonlydir.
   sudo mv <dir>/dump.rdb <dir>/dump.rdb.before-restore
   sudo mv <dir>/appendonlydir <dir>/appendonlydir.before-restore
   sudo cp /path/to/backup/dump.rdb <dir>/dump.rdb
   sudo chown --reference=<dir> <dir>/dump.rdb
   # Only with appendonly yes: set it to "no" in /etc/redis-stack.conf, so that Redis loads the dump
   sudo systemctl start redis-stack-server
   redis-cli DBSIZE
   # Only with appendonly yes: let Redis write a new append-only file from the restored data ...
   redis-cli CONFIG SET appendonly yes
   redis-cli INFO persistence | grep aof_rewrite   # wait until aof_rewrite_in_progress is 0
   # ... and only then set "appendonly yes" in /etc/redis-stack.conf again
   ```
   These steps follow Redis's own documentation. They were not tried on an AutoBot node.

**Estimated Recovery Time**: 5-30 minutes (depending on restore need)

---

### Scenario 4: AI Stack or LLM Failure (<aiml-ip>, LLM node)

**Impact**: LLM responses fail, embeddings unavailable

Two services, deployed by different roles. Check both:

| Service | Unit | Port and health path | Deployed by |
|---|---|---|---|
| Ollama (LLM inference) | `ollama` | `11434`, `/api/version` | `roles/llm` (SLM roles **LLM CPU Node** / **LLM GPU Node**) |
| AI Stack API | `autobot-ai-stack` | `8080`, `/health` | `roles/ai-stack` |
| ChromaDB (the AI Stack starts after it) | `autobot-chromadb` | `8100`, `/api/v2/heartbeat` | `roles/ai-stack` |

**Symptoms**:
- Chat responses time out
- `curl http://<llm-ip>:11434/api/version` fails (Ollama), or `curl http://<aiml-ip>:8080/health` fails (AI Stack)
- Backend logs show Ollama connection errors

**Recovery Steps**:

1. **Check the services**
   ```bash
   ssh autobot@<llm-ip>
   sudo systemctl status ollama --no-pager
   ssh autobot@<aiml-ip>
   sudo systemctl status autobot-chromadb autobot-ai-stack --no-pager
   ```

2. **Restart what is down** (ChromaDB before the AI Stack)
   ```bash
   sudo systemctl restart ollama                              # on the LLM node
   sudo systemctl restart autobot-chromadb autobot-ai-stack   # on the AI Stack node
   ```

3. **Verify the models are present**
   ```bash
   curl http://<llm-ip>:11434/api/tags
   ```
   Compare with the models the role pulls: `llm_cpu_models` on every LLM node and `llm_gpu_models`
   on GPU nodes, both in `autobot-slm-backend/ansible/roles/llm/defaults/main.yml`. That file is
   the list; it is not copied here, so it cannot drift.

4. **If models are missing**, re-run the LLM role through the SLM: the **Roles** page, **Redeploy** on
   **LLM CPU Node** or **LLM GPU Node** for that node. Redeploy re-runs the role's playbook, which pulls
   the models and then checks that each one it meant to pull is present. **Code Sync does not do
   this**: it updates code and never runs the `llm` role. Don't pull by hand on the node.

**Estimated Recovery Time**: 5-20 minutes

**Fallback**: Without an LLM node, inference falls back to cloud providers if any are configured.

---

### Scenario 5: NPU Worker Failure (<npu-ip>)

**Impact**: Slower embeddings (falls back to cloud/CPU)

**Symptoms**:
- Embedding generation slower
- Backend logs show NPU connection warnings
- `curl http://<npu-ip>:8081/health` fails

**Recovery Steps** (unit, port and path from `roles/npu-worker`):

1. **Check NPU worker status**
   ```bash
   ssh autobot@<npu-ip>
   sudo systemctl status autobot-npu-worker --no-pager
   ```

2. **Restart NPU service**
   ```bash
   sudo systemctl restart autobot-npu-worker
   ```

3. **Verify OpenVINO** with the worker's own interpreter, the one its unit runs
   ```bash
   /opt/autobot/autobot-npu-worker/venv/bin/python -c "import openvino.runtime as ov; print(ov.Core().available_devices)"
   ```

**Estimated Recovery Time**: 5-10 minutes

**Fallback**: System automatically falls back to cloud embeddings.

---

### Scenario 6: Browser VM Failure (<browser-ip>)

**Impact**: Browser automation unavailable

**Symptoms**:
- Playwright operations fail
- Browser automation workflows error
- `curl http://<browser-ip>:9001/health` fails (`playwright_port` in `roles/browser/defaults/main.yml`)

**Recovery Steps**:

1. **Check Playwright**
   ```bash
   ssh autobot@<browser-ip>
   sudo systemctl status autobot-playwright --no-pager
   ```

2. **Restart Playwright**
   ```bash
   sudo systemctl restart autobot-playwright
   ```

3. **If Chromium is missing**, re-run the browser role through the SLM: the **Roles** page, **Redeploy**
   on **Browser Automation** for that node. The `browser` role installs Chromium into
   `/var/lib/autobot/playwright-browsers`, the path the service reads. Code Sync reinstalls it only
   when the browser worker's Node.js dependencies changed. A hand-run `npx playwright install chromium`
   installs into the invoking user's cache instead, where the service never looks.

**Estimated Recovery Time**: 5-15 minutes

---

### Scenario 7: Complete System Failure

**Impact**: All services down

**Recovery Steps**:

1. **Power the nodes on in dependency order**, with your hypervisor's own tools (or the host
   itself, on bare metal). The order follows the systemd units' `After=` lines:

   | Order | Node | Units | Why this position |
   |---|---|---|---|
   | 1 | Database node and SLM node | `redis-stack-server`, `postgresql` | `autobot-backend` and `autobot-celery` start `After=redis-stack-server.service` |
   | 2 | AI Stack, LLM, NPU, browser nodes (any order) | `autobot-chromadb` → `autobot-ai-stack`, `ollama`, `autobot-npu-worker`, `autobot-playwright` | Nothing below waits on them at boot, but the backend degrades until they answer |
   | 3 | Backend node | `autobot-backend`, then `autobot-celery` | Celery starts `After=autobot-backend.service` |
   | 4 | Frontend node | `nginx` (`roles/frontend` installs the `autobot-frontend` site) | Serves the UI that calls the backend |

   **Single host** (every role on one machine): power it on. The units are enabled, and systemd
   applies the same `After=` order itself.

2. **Wait for the nodes to boot** (2-3 minutes), then check for units that did not come up:
   ```bash
   systemctl --failed --no-pager
   ```

3. **Start anything that failed**, in the table's order, for example:
   ```bash
   sudo systemctl start autobot-backend
   ```

4. **Verify the backend**
   ```bash
   sudo systemctl status autobot-backend --no-pager
   curl http://localhost:8001/api/health
   ```

**Estimated Recovery Time**: 15-30 minutes

---

## Backup and restore

AutoBot has two backup mechanisms. Neither copies off the machine on its own: keep copies elsewhere
yourself (VM snapshots, an off-site copy of the backup directories).

### SLM backups (GUI and API)

The SLM's **Backups** page (`autobot-slm-frontend/src/views/BackupsView.vue`) and its API
(`/api/stateful/backups`, `autobot-slm-backend/api/stateful.py`) back up three services on a node,
**on demand**:

| `service_type` | What is captured | Restore from the SLM |
|---|---|---|
| `redis` | a new `BGSAVE`, then the node's `dump.rdb` copied to SLM backup storage | **Yes**: **Restore** in the GUI, or `POST /api/stateful/backups/{id}/restore` |
| `postgres` | a `pg_dumpall` of the cluster | No: operator restore |
| `secrets` | an SQLite online snapshot of the backend's `secrets.db` | No: operator restore, [below](#secrets-store-backup-and-restore-18281) |

- Storage: `SLM_BACKUP_DIR` (default `/var/lib/slm/backups`) on the SLM host. Each completed backup
  records a sha256, which `verify_backup_integrity` checks. It answers valid only when the file can be
  read and equals a recorded sha256.
- A backup is completed only when its file is on the SLM host and has the sha256 the node gives for the
  original. If the copy fails or differs, or the node gives no sha256, the backup is failed and the page shows the
  reason. What arrived of the file stays until you delete the entry; retention does not remove failed backups.
- A backup from before this rule (#24375) can be completed without a file on the SLM host. The page then shows "The file
  of this backup is not on the server" and offers no restore. Such entries are not changed. A damaged copy recorded then
  can't be recognised, because its own sha256 was stored.
- **After a change of the storage directory** the files stay where they were: until #13307 it was `~/slm-backups` of the
  service user, and `SLM_BACKUP_DIR` can be changed. Those backups are still checked, restored and, when you delete the
  entry, removed: the entry has the whole path, and the file's name begins with the backup's id. Retention leaves them
  alone.
- Retention counts and removes only backups whose file is in today's storage directory.
- The dump itself has to succeed as well (#24395). A `pg_dumpall` that fails at any point makes the backup failed, with
  what it said. A Redis backup is taken only from a save that began after the backup did: a save that is already
  running is waited for, then Redis is asked for another. `AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S` (default 300) is the time
  for each of the two. Raise it for a large dataset: a backup whose save takes longer is failed.
- The scripts and playbooks outside the SLM (`utils/backup.sh`, `backup-node-data.yml`, the data migration and the
  access control role), the redis role's nightly backup and `deploy-hybrid.sh` take a Redis dump with one script,
  `ansible/_shared/files/redis_dump.sh` (#24401): a new snapshot for that run or an error. See the Ansible README, "How
  a Redis dump is taken".
- Retention (`services/backup.py` `apply_retention`): after each successful `redis` or `postgres`
  backup, older completed backups of that node and type beyond `SLM_BACKUP_RETENTION_COUNT`
  (default 10) or older than `SLM_BACKUP_RETENTION_DAYS` (default 30) are pruned. Secrets backups are
  never pruned automatically (#17038).
- **No schedule.** Nothing triggers SLM backups periodically. Create them from the Backups page or
  the API, for example before an update.
- Restore is offered for Redis only (#19455). Restoring a PostgreSQL or secrets backup through the
  Redis restore path would overwrite Redis's data, so the SLM refuses it.

#### What a Redis restore does

The steps are in `autobot-slm-backend/services/redis_restore.py`, the file names and shell lines in
`redis_restore_files.py` and the making of append-only data in `redis_restore_aof.py` beside it. Redis keeps running
until everything it needs lies complete on the node. Steps 3a and 3b, and the parts about `appendonlydir`, apply only
when Redis keeps an append-only file:

| Step | When it fails |
|---|---|
| 1. The stored file is there, and its sha256 is the recorded one | Refused, Redis is not touched |
| 2. Redis says where its data is, whether it keeps an append-only file, and that it is no replica. With the file: also its program, modules and their settings, user, database count, file names and `maxmemory`; no cluster, and Redis 7 or newer. `appendonlydir` is a plain folder (no symbolic link, no mount point), and the SLM's Redis user may read and delete the restore's mark key | Refused, Redis is not touched |
| 3. The file is copied into Redis's directory as `dump.rdb.restore-<token>`, and its sha256 is compared there | Refused, the copy is removed, Redis is not touched |
| 3a. The disk has twice the backup's size free, the memory has room for a second copy of the data, and the data is not clearly larger than `maxmemory` | Refused, the copy is removed, Redis is not touched |
| 3b. A second, temporary `redis-server` loads the copy in `slm-restore-<token>/` and writes an append-only folder from it; it is then stopped | Refused, the temporary server is stopped, its folder is removed, Redis is not touched |
| 4. Redis saves its data (`BGSAVE`) | Refused, the copy is removed, Redis is not stopped |
| 5. Redis is stopped | Redis is started again |
| 6. `dump.rdb` gets the second name `dump.rdb.before-restore-<token>`, and the copy takes its place. `appendonlydir` is renamed to `appendonlydir.before-restore-<token>`, and the made folder takes its place | The previous file gets its name back, and Redis is started |
| 7. Redis is still off | As in step 8 |
| 8. Redis is started, has loaded the data, and says that it still keeps it in `dump.rdb`. With the append-only file: it is on, its last rewrite and write succeeded, and Redis has the mark that was written into the made files | Redis is stopped, what is in the place of `dump.rdb` becomes `dump.rdb.failed-restore-<token>-<n>`, the previous file gets its name back, and Redis is started. An append-only folder made from the backup becomes `appendonlydir.failed-restore-<token>-<n>`, and the previous one gets its name back |

- **The temporary server** (append-only file only) runs the same program, modules, module settings and database count
  as the service, as the service's user, on a unix socket only, with no TCP port. It gets no configuration file, so it
  loads no module twice and takes over no replication, cluster, ACL or include setting; it has no password, and its
  socket is in a folder that only its user and `sudo` can enter. It is a transient systemd unit,
  `slm-redis-restore-<token>`, which the node stops by itself after three step times, also when the SLM is gone. Nothing
  in Redis's configuration is changed. Redis before version 7 keeps a single append-only file; a restore there is
  refused, so restore by hand. So is a module path, argument or setting that holds `$`, which systemd would replace, a
  module argument that begins with `--`, and a module setting or argument named like a credential, which others on the
  node could read.
- **Room.** With the append-only file the node needs, while Redis runs, free memory for a second copy of the data and
  free disk for a second copy of the backup and for the new append-only files. With too little, nothing is done. The same
  when the backup says its data took more than `maxmemory` (with an evicting policy, more than 110 percent of it, since
  the recorded figure includes buffers): Redis would evict keys or refuse writes after the start.
- **Writes during the restore** are not in the backup and not in the restored data. With an append-only file they are
  in the previous one up to the stop.
- **How recent the previous data is.** It is the save of step 4, and the answer gives its time. What was written after it
  is in it only when Redis saves once more as it stops. Redis does so when it has save rules, the disk has room and its
  unit gives it the time. To lose nothing, stop what writes to Redis before you restore.
- **A replica** takes its master's data again after every start, so a restore there is refused: restore on the master.
  A replica that was made a master only while it ran (`REPLICAOF NO ONE`, not written to its configuration) is a replica
  again after the restart. The restore then counts as failed, and the previous data is in the `before-restore` file. With an
  append-only file, the `appendonlydir.before-restore-<token>` folder holds it too.
- **If something else starts Redis in between**, the restore is undone and the answer says so. It may have loaded its old
  data before the swap. Systemd does this when a service that wants Redis starts on the same node, and so can a playbook,
  a person, or the SLM itself when `auto_restart_services` is on and Redis is reported as failed.
- **Settings that are not in Redis's configuration file.** If `dir`, `dbfilename` or `appendonly` were changed with
  `CONFIG SET` and not written to the file, Redis reads another file after the start. The restore then counts as failed,
  and its previous data can't be made live by a start either: the answer says which file Redis uses now. The
  previous data is then in the `before-restore` file, since Redis may write over `dump.rdb`. Run `CONFIG REWRITE`, or
  correct the file, before you restore.
- **The outcome** is shown on the Backups page, under **Restores**, and written to the SLM's log. It says whether Redis
  runs, on which data, and names every file the restore left with what that file may hold. What the node did not answer
  is said to be unknown. A restore is shown as **Running** until it ends, then as **Succeeded**, **Failed** (refused
  before Redis was stopped, or failed after) or **Interrupted**. The result stays after a reload and after a restart of
  the SLM. It is kept in the node's event log, and clearing alerts or old errors does not remove it.
- **What stays on the node.** After a restore the previous data stays as `dump.rdb.before-restore-<token>`. After a failed
  one a `dump.rdb.failed-restore-<token>-<n>` stays for each try that found something in the data file's place. It holds
  the restored data, or data Redis wrote during the restore when something else had started it: compare it before you
  remove it. With an append-only file the same goes for `appendonlydir.before-restore-<token>` and
  `appendonlydir.failed-restore-<token>-<n>`. Nothing removes these but you. Each is as large as the data. The working
  folder `slm-restore-<token>` is removed by the restore; one that stays after the SLM was killed holds only a copy of
  the backup and what was made from it.
- **A file system without hard links** can't keep the previous file under a second name, so a restore there fails at
  step 6. Redis is started again on its data, which was never replaced.
- **A backup without a recorded checksum** is restored, and the answer says that nothing tells whether its file is
  unchanged.
- **A backup whose file never reached the SLM** is refused.
- **One at a time.** A restore is refused while another restore or a Redis backup of the same node runs, and the backup
  being restored can't be deleted and isn't pruned. A Redis backup of a node with a running restore is failed at once,
  with that reason; make it again when the restore has ended. PostgreSQL and secrets backups are not affected.
- **If the SLM stops or restarts during a restore**, it undoes the restore first. Its unit allows 45 seconds for a stop.
  If that is too short, or the SLM is killed, nothing is left to start Redis again: start it on the node. If Redis does
  not run on `dump.rdb`, the previous data is in the `before-restore` file. The Backups page shows such a restore as
  **Interrupted**; when the SLM was killed, it can't say what had been done.
  With an append-only file, read the next point **before** you start it.
- **An interrupted restore with an append-only file: put the folder back before any start.** If the SLM, the connection or
  the node stopped during a restore, and the SLM's log has no "Restore completed on" line for it, the live folder may be
  missing or may be the restored one. A Redis that starts without the folder begins an empty one and ignores
  `dump.rdb`, and a node restart starts Redis by itself. Look for the folder of that restore:
  ```bash
  sudo ls /var/lib/redis-stack
  ```
  Its name is `appendonlydir.before-restore-<token>`, where the token begins with the restore's start time. Folders of
  earlier, completed restores carry other tokens: leave them. If it is there, set the two variables and paste the whole
  block. Each step runs only when the one before it worked, so a mistyped name changes nothing, and nothing is deleted:
  ```bash
  dir=/var/lib/redis-stack
  token=REPLACE_WITH_THE_TOKEN
  sudo test -d "$dir/appendonlydir.before-restore-$token" &&
    sudo systemctl stop redis-stack-server &&
    { sudo test ! -e "$dir/appendonlydir" ||
      sudo mv -T "$dir/appendonlydir" "$dir/appendonlydir.set-aside-$token"; } &&
    sudo mv -T "$dir/appendonlydir.before-restore-$token" "$dir/appendonlydir" &&
    sudo test -d "$dir/appendonlydir" &&
    sudo systemctl start redis-stack-server
  ```
  These commands were not tried on an AutoBot node.
- `AUTOBOT_SLM_REDIS_RESTORE_STEP_TIMEOUT_S` (default 300) is the time for the copy, again for Redis to stop, and again
  for it to load the data. With an append-only file the temporary server has the same time to load the backup and again
  to write the files. Raise it for a large dataset: a restore that takes longer there is undone, or refused. The save of step 4
  has `AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S`, as a backup does.

**Restoring a `postgres` backup (operator).** The artifact is a gzipped `pg_dumpall --clean --if-exists`.
It is readable by its owner only, the service user of the SLM, so copy it from the SLM host with `sudo`.
On the PostgreSQL node, with the backend and SLM services stopped:
```bash
gunzip -c <backup>.sql.gz | sudo -u postgres psql -X postgres 2>&1 | tee /tmp/autobot-restore.log
grep ERROR /tmp/autobot-restore.log
```
Expect exactly two errors, both harmless: `current user cannot be dropped` and
`role "postgres" already exists`. The dump drops and recreates every role, including the one
running the restore. Any other `ERROR` line needs investigating before the services start again.

**Don't add `-v ON_ERROR_STOP=1`.** `--clean` drops each database before recreating it, and the
dump drops roles after that. Stopping on the first error aborts after the databases are already
gone, at `DROP ROLE IF EXISTS postgres`, which leaves no data at all. This was checked on a
PostgreSQL 16 scratch cluster: with the flag the database was dropped and not restored, and
without it the data came back with the two errors above.

`--clean` drops and recreates every database in the dump, so take a fresh backup of the current state first.

### Scheduled PostgreSQL dumps (systemd timer)

The postgresql role installs `autobot-pg-backup.timer`
(`autobot-slm-backend/ansible/roles/postgresql/tasks/backup.yml`), on by default
(`postgresql_backup_enabled`):

- Nightly at `postgresql_backup_on_calendar` (default `*-*-* 02:30:00`, with up to 15 minutes of
  random delay), it writes `postgresql-all-<timestamp>.sql.gz` (`pg_dumpall`) to
  `postgresql_backup_dir` (default `/var/backups/autobot/postgresql`) on the PostgreSQL node.
- A dump that fails or stops half way leaves no file, and the service ends with an error.
- It deletes its own dumps older than `postgresql_backup_retention_days` (default 14).
- These dumps are local files. They aren't rows on the SLM's Backups page, and the SLM doesn't restore them.
  Restore one with the `psql` command above.

Check it: `systemctl list-timers autobot-pg-backup.timer` and `journalctl -u autobot-pg-backup.service`.

### Verifying a backup set

`autobot-slm-backend/ansible/verify-backup-restore.yml` restores every artifact into a scratch
directory and checks it (checksums, the PostgreSQL dump, `redis-check-rdb`, archive contents)
without touching live data.

### Deleting a backup on the Backups page

A backup that is in progress is not deleted, and neither is a pending one whose job may still start. A
backup left pending because the SLM server restarted before its job ran has no job any more, and can be
deleted. This holds only while the SLM runs as one process, as its unit starts it (uvicorn without
`--workers`): each process knows only its own jobs, so a second one would delete a backup the first is about
to make.

While a backup is being deleted or pruned, a restore of it is refused with "The backup is being deleted", and a second
delete with "Backup is already being deleted" (#24427). If the database fails after the file was removed, or the request
is cancelled then (for example by a stop of the SLM), the entry stays and says that its file is not on the server;
delete it again. Retention removes an entry over the count only while that many newer backups are still there.

When the SLM starts, it marks backups that were in progress or pending as failed, with the reason: their job ended with
the old process (#24368). Nothing is deleted. Such a backup can be deleted like any other failed one.

### Secrets-store backup and restore (#18281)

The secrets store (`secrets.db` in the backend's data directory) is backed up by the SLM backup
service as service type `secrets`: a consistent SQLite online-backup snapshot, copied to SLM backup
storage with a recorded sha256. Create it with `POST /api/stateful/backups`
with `service_type: "secrets"` for the node that carries the backend role; with no such node the
backup is refused and its row is `failed` with the reason.
Old secrets backups are never pruned automatically (no agent deletes stored credential data, #17038).
The snapshot runs on that node as the backend service user (`sudo -n -u`, no password prompt, skipped when the
ssh user already is that user), because the data directory is `0750` to its group. The SLM learns the data
directory and user from `SLM_BACKEND_DATA_DIR` / `SLM_BACKEND_SERVICE_USER`, rendered into its unit from the
backend role's `backend_data_dir` / `backend_user`.

**Only `encrypted_value` is ciphertext.** Secret values stay Fernet-encrypted exactly as stored, but secret
names, descriptions, scopes, metadata and the audit table travel as plaintext in the artifact, so treat the
backup file as sensitive; the key
(`AUTOBOT_SECRETS_KEY` or `<data_dir>/secrets.key`) is never copied. A restore
therefore works only on a host that holds the **same key**. Without it the snapshot is unreadable.
Key escrow is a separate decision, tracked in #16406.

Restore (operator, on the backend host, with the backend stopped):

1. Confirm the artifact: the backup row must be `completed`, and its sha256 must equal the checksum
   recorded on the row (`verify_backup_integrity`).
2. Keep the current `secrets.db` aside (do not delete it), then place the snapshot at
   `<data_dir>/secrets.db`, owned by the backend service account, mode `0600`.
3. Make sure the same key is in force (the env var, or `<data_dir>/secrets.key`).
4. Start the backend and read one known secret through the secrets API. A decrypt error means the
   key differs from the one that wrote the snapshot.

The OAuth bundle strip (#13630) and any later destructive secrets proposal call one verifier,
`verify_backup`, which accepts a `backup_reference` only for a completed, intact secrets backup newer
than `AUTOBOT_SECRETS_BACKUP_MAX_AGE_S` (default one day), and refuses otherwise.

## Health Monitoring

### Automated Health Checks

```bash
#!/bin/bash
# health_check.sh - Run every 5 minutes via cron

check_service() {
    if ! curl -sk --max-time 5 "$1" > /dev/null 2>&1; then  # -k: the frontend's certificate may be self-signed
        echo "ALERT: $2 is DOWN at $(date)" | mail -s "AutoBot Alert: $2" admin@example.com
        return 1
    fi
    return 0
}

check_service "http://localhost:8001/api/health" "Backend API"
check_service "https://<frontend-ip>/" "Frontend"   # nginx, frontend_port 443 (roles/frontend)
check_service "http://<llm-ip>:11434/api/version" "Ollama"
check_service "http://<aiml-ip>:8080/health" "AI Stack"

# Redis check
if ! redis-cli -h <database-ip> ping > /dev/null 2>&1; then
    echo "ALERT: Redis is DOWN at $(date)" | mail -s "AutoBot Alert: Redis" admin@example.com
fi
```

### Key Metrics to Monitor

| Service | Metric | Warning Threshold | Critical Threshold |
|---------|--------|-------------------|-------------------|
| Backend | Response time | > 1s | > 5s |
| Redis | Memory usage | > 80% | > 95% |
| Redis | Connected clients | > 100 | > 500 |
| Ollama | Request latency | > 10s | > 30s |
| VMs | CPU usage | > 80% | > 95% |
| VMs | Disk usage | > 80% | > 95% |

---

## Contact Information

| Role | Contact | Escalation Time |
|------|---------|-----------------|
| Primary On-Call | [To be configured] | Immediate |
| Secondary On-Call | [To be configured] | 15 minutes |
| Infrastructure Lead | [To be configured] | 30 minutes |

---

## Post-Incident Review

After any significant outage:

1. **Document the incident**
   - Timeline of events
   - Root cause
   - Actions taken
   - Resolution time

2. **Update procedures**
   - Add new failure scenarios if needed
   - Improve detection if delayed
   - Automate recovery where possible

3. **Preventive measures**
   - Implement additional monitoring
   - Add redundancy if needed
   - Update backup frequency if RPO was missed

---

## Related Documentation

- [Distributed VM Architecture](../adr/001-distributed-vm-architecture.md)
- [Redis Schema](../architecture/redis-schema.md)
- [Infrastructure Deployment](../developer/INFRASTRUCTURE_DEPLOYMENT.md)

---

**Author**: mrveiss
**Copyright**: © 2025 mrveiss
