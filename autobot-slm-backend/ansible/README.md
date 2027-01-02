# AutoBot Hyper-V Deployment System

## Overview

This Ansible deployment system migrates AutoBot from Docker containers to native, role-based Hyper-V VMs for enhanced performance, security, and scalability. AutoBot has no fixed machine count: roles can be co-located in Docker, on one VM, or split across however many machines an operator chooses. The example below shows one reference layout with one machine per role.

## Architecture

### Example Role Distribution

**From Docker Containers:**
```
Containers → Roles (one worked example, machine count is a deployment choice)
├── dns-cache          → Frontend role - DNS cache service
├── redis              → Database role - Redis Stack
├── browser-service    → Browser role - Playwright automation
├── frontend           → Frontend role - Vue.js application
├── ai-stack           → AI/ML role - AI inference server
├── npu-worker         → AI/ML role - NPU acceleration
├── models             → Database role - Model storage
└── autobot (backend)  → Backend role - FastAPI server
```

**To Role-Based Architecture:**
```
Frontend role     - Ubuntu Server 22.04 LTS
├── nginx (reverse proxy & static files)
├── Node.js 20+ (Vue.js frontend)
├── DNS cache (unbound)
└── Frontend assets & builds

Backend role      - Ubuntu Server 22.04 LTS
├── Python 3.14+ (FastAPI server)
├── Backend APIs & services
├── Log aggregation (rsyslog)
└── Application state management

Database role     - Ubuntu Server 22.04 LTS
├── Redis Stack 7.4+ (primary database)
├── Model storage & versioning
├── Data persistence & backups
└── Database monitoring

AI/ML role        - Ubuntu Server 22.04 LTS
├── AI Stack (LLM inference)
├── NPU Worker (hardware acceleration)
├── Intel OpenVINO & drivers
└── Model serving & optimization

Browser role      - Ubuntu Desktop 22.04 LTS
├── Playwright automation
├── Chrome/Firefox browsers
├── VNC server (remote access)
└── Desktop automation services
```

Each role above may run on its own machine, be co-located with others, or run more than one
instance — there is no fixed count.

## Quick Start

### 1. Prepare VM Infrastructure

```bash
# On Windows host - create VMs with PowerShell
.\scripts\hyperv\create-autobot-vms.ps1

# Discover VM IPs after Ubuntu installation
.\scripts\hyperv\discover-vm-ips.ps1 -UpdateInventory
```

### 2. Update Inventory

Edit `inventory/production.yml` with your machines' IP addresses, one group per role:

```yaml
all:
  vars:
    ansible_user: autobot
    ansible_ssh_private_key_file: ~/.ssh/autobot_key
  children:
    frontend:
      hosts:
        autobot-frontend:
          ansible_host: <frontend-ip>  # Update with your IP
    backend:
      hosts:
        autobot-backend:
          ansible_host: <backend-ip>  # Update with your IP
    # ... etc for every role group; co-locate groups on one host or split
    # them across as many machines as the deployment needs
```

### 3. Test Connectivity

```bash
ansible all -m ping
```

### 4. Deploy AutoBot

```bash
# Full deployment (recommended for first run)
./deploy.sh --full

# Or step-by-step deployment
./deploy.sh --base-system    # Install base system
./deploy.sh --services       # Install services
./deploy.sh --data-migration # Migrate data
./deploy.sh --start          # Start services
```

## Deployment Scripts

### Main Deployment Script

```bash
./deploy.sh [OPTIONS]

Options:
  --full             Complete deployment (base + services + data + start)
  --base-system      Install base system only (Ubuntu updates, users, security)
  --services         Install AutoBot services only
  --data-migration   Migrate data from Docker/existing system
  --start            Start AutoBot services
  --stop             Stop AutoBot services
  --restart          Restart AutoBot services
  --health-check     Validate all services are healthy
  --rollback         Unavailable: refuses with an error; use the SLM updater to roll back (Maintenance > Updates > Code Sync, gated by SLM_ROLLBACK_ENABLED)
  --help             Show this help message
```

### Service-Specific Deployments

A deployed host is updated through the SLM's builtin updater (**Maintenance → Updates → Code Sync**),
which runs the role dispatcher `playbooks/deploy_role.yml` with each node's `role_name`
(frontend, backend, browser, redis, …). Don't run playbooks by hand against a deployed host; a role
the updater cannot deploy is a gap to fix there.

## File Structure

```
ansible/
├── README.md                 # This file
├── deploy.sh                 # Main deployment script
├── ansible.cfg              # Ansible configuration
├── requirements.yml         # Ansible collections/roles
├── inventory/
│   ├── production.yml       # Production VM inventory (template)
│   ├── development.yml      # Development inventory
│   └── group_vars/
│       ├── all.yml          # Global variables
│       ├── frontend.yml     # Frontend VM variables
│       ├── backend.yml      # Backend VM variables
│       ├── database.yml     # Database VM variables
│       ├── aiml.yml         # AI/ML VM variables
│       └── browser.yml      # Browser VM variables
├── playbooks/
│   ├── deploy-full.yml      # Complete deployment orchestration
│   ├── deploy-base.yml      # Base system setup
│   ├── deploy_role.yml      # One role dispatcher: -e role_name=frontend|backend|browser|...
│   ├── deploy-database.yml  # Database VM deployment
│   ├── deploy-aiml.yml      # AI/ML VM deployment
│   ├── data-migration.yml   # Data migration from Docker
│   ├── health-check.yml     # Service health validation
│   └── rollback-dependencies.yml  # Dependency rollback (no deployment rollback playbook, #17657)
├── roles/
│   ├── base-system/         # Ubuntu base system setup
│   ├── autobot-frontend/    # Frontend service role
│   ├── autobot-backend/     # Backend service role
│   ├── autobot-database/    # Database service role
│   ├── autobot-aiml/        # AI/ML service role
│   ├── autobot-browser/     # Browser service role
│   ├── data-migration/      # Data migration utilities
│   └── monitoring/          # System monitoring setup
├── templates/
│   ├── nginx/               # Nginx configuration templates
│   ├── systemd/             # Systemd service files
│   ├── environment/         # Environment variable files
│   └── config/              # Application configuration
├── files/
│   ├── keys/                # SSH keys and certificates
│   ├── scripts/             # Utility scripts
│   └── configs/             # Static configuration files
└── utils/
    ├── backup.sh            # Backup utilities
    ├── restore.sh           # Restore utilities
    ├── health-check.sh      # Health checking script
    └── migration-helper.sh  # Data migration helper
```

## Configuration

### Network Settings

The system uses your internal network configuration (subnet and gateway are set during
install and are never hardcoded):
- **Network**: your deployment's internal subnet
- **Gateway**: your Hyper-V host
- **DNS**: 8.8.8.8, 1.1.1.1

### Service Ports

| Service | Role | Internal Port | External Port | Description |
|---------|-------|---------------|---------------|-------------|
| Vue.js Frontend | Frontend | 5173 | 80 (nginx) | Web interface |
| FastAPI Backend | Backend | 8001 | 8001 | API server |
| Redis Stack | Database | 6379 | 6379 | Database |
| Redis Insight | Database | 8001 | 8002 | DB management |
| AI Stack | AI/ML | 8080 | 8080 | AI inference |
| NPU Worker | AI/ML | 8081 | 8081 | NPU acceleration |
| Playwright | Browser | 3000 | 3000 | Browser automation |
| VNC Server | Browser | 5901 | 6080 | Remote desktop |

## Data Migration

### Automated Migration Process

1. **Export from Docker**:
   ```bash
   # Redis data export: a new snapshot, or an error (see "How a Redis dump is taken" below)
   # The partial name keeps an earlier dump.rdb until the new one is complete
   (umask 077; docker exec -i autobot-redis sh -s -- --out=- < _shared/files/redis_dump.sh > ./backup/dump.rdb.partial \
     && mv ./backup/dump.rdb.partial ./backup/dump.rdb)

   # Model files export
   docker cp autobot-ai-stack:/app/models ./backup/

   # Configuration export
   docker cp autobot-backend:/app/config ./backup/
   ```

2. **Transfer to VMs**:
   ```bash
   # Automated by the data-migration playbook, through this directory's script
   ./deploy.sh --data-migration
   ```

3. **Import to the role machines**:
   ```bash
   # Redis data: the data-migration playbook of step 2 imports it, into a Redis that holds no data

   # Model files sync
   rsync -av backup/models/ autobot@<aiml-ip>:/opt/autobot/models/
   ```

## Service Management

### SystemD Service Files

All services are managed via systemd with proper dependencies:

```bash
# Check service status
systemctl status autobot-backend
systemctl status autobot-frontend
systemctl status autobot-ai-stack
systemctl status autobot-npu-worker
systemctl status redis-stack-server

# Service logs
journalctl -u autobot-backend -f
journalctl -u autobot-frontend -f
```

### Service Dependencies

```
Redis (Database) → Backend → AI/ML → Frontend → Browser
     ↑                                                ↓
     └─────────────── Model Storage ← ─────────────────┘
```

## Monitoring & Health Checks

### Built-in Health Checks

```bash
# Run comprehensive health check
./utils/health-check.sh

# Individual service health
curl http://<frontend-ip>/health  # Frontend
curl http://<backend-ip>:8001/api/health  # Backend
curl http://<aiml-ip>:8080/health  # AI Stack
curl http://<npu-ip>:8081/health  # NPU Worker
redis-cli -h <database-ip> ping  # Redis
```

### Log Aggregation

All logs are centralized on the backend role's machine:
- **Location**: `/var/log/autobot/`
- **Retention**: 30 days, 100MB max per service
- **Format**: JSON structured logs

## Backup & Recovery

### Automated Backups

```bash
# Full system backup
./utils/backup.sh --full

# Service-specific backups
./utils/backup.sh --redis
./utils/backup.sh --models
./utils/backup.sh --configs
./utils/backup.sh --data
```

`--full` and `--data` copy the backend's data: chats, conversation files, workspaces, the knowledge store and the
databases. They are in two folders: the data folder, read from the backend's `.env`, and `data/` beside the backend's
code. The keys in them (`service-keys/`, `secrets.key`) are left out on purpose, so this data alone never opens the
stored secrets. Keep a copy of `secrets.key` somewhere else: without it the secrets in a restored backup cannot be read.
`--full` and `--configs` also copy `/etc/autobot/`, which holds keys of the services: keep those backups safe.

#### How a Redis dump is taken

`utils/backup.sh`, `backup-node-data.yml`, `playbooks/data-migration.yml`, the access control role, the redis role's
nightly `redis-backup.sh` and `deploy-hybrid.sh` all use `_shared/files/redis_dump.sh` (#24401). The redis role
installs it as `/usr/local/bin/redis_dump.sh`, before the backup script that runs it. `redis-cli --rdb` has Redis make a snapshot for that run, so no file of Redis is
read and no pause is guessed. The step fails, and says why, when Redis is not there, refuses the credential, cannot
finish the save or takes longer than the limit; a file of the snapshot's name exists only when it is complete, and only
its owner can read it.

- **Password.** Read from `/etc/autobot/redis-backup.env` on the machine that takes the dump (the redis role writes it),
  with `sudo -n` when the user may not read it. The data migration reads that file on the machine it runs on. Set
  `redis_backup_env_file` for another file of the same form.
- **Time limit.** 300 seconds. Set `redis_dump_timeout_s` for a playbook, `AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S` for
  `utils/backup.sh` and `deploy-hybrid.sh`, `REDIS_BACKUP_BGSAVE_TIMEOUT_SECONDS` for the nightly backup.
- **`deploy-hybrid.sh --migrate`** only exports, and ends with an error: nothing is imported. Without a local
  `autobot-redis` container it says there is nothing to migrate and ends well.

#### What the data migration moves

- `deploy-full.yml` moves nothing of an old Docker setup unless `-e migrate_docker_data=true` is passed.
- A database and its `-wal`, `-shm` and `-journal` files are one group: any of them at the target occupies all, and
  they move or stay together. The database is moved last, so a stopped run never leaves it without its log. After a
  stop while replacing, a sidecar may still stand under its own name while its database is already
  `<name>.before-migration-<run>`: rename it to `<name>.before-migration-<run>-wal` (or `-shm`, `-journal`).
- A name with a line break, and a file whose folder is taken by a file at the target, are named and left.
- A file that is already at a target is left as it was and named. `-e migration_replace_target_files=true` replaces
  files in data, logs and models, keeping the old one as `<name>.before-migration-<run>`. Settings (`/etc/autobot`) and
  env files are never replaced.
- Only the files and folders the run puts there change their owner.
- Files arrive in `<target>.incoming-<run>` beside the target. What was not moved stays there, closed to others.
- The headline of the summary follows what happened.

#### When the data migration imports Redis data

The migration stops when there is no `autobot-redis` container. Before it stops the database host's Redis it asks it,
and it imports only when all of these hold:

| Asked | Otherwise |
|---|---|
| It answers | Not imported: treated as holding data |
| It has finished loading | Not imported, whatever was passed |
| It is a process of the unit that is stopped: `/proc/<process_id>/cgroup` names the unit's `ControlGroup` | Not imported |
| No database holds a key | Not imported, unless `-e migration_replace_target_data=true` |
| `appendonly` is `no`, running and in its configuration file | Not imported: Redis would load its append-only file and ignore `dump.rdb` (#17933). Also checked after the start |
| It is no replica | Not imported: it takes its master's data again |
| It says its `dir` and `dbfilename` | Not imported |

- A refused import ends the migration: Redis is not stopped, and no models, settings, data or logs are moved. A run of
  its own fails. With `-e migration_redis_optional=true` (set by `deploy-full.yml`, which never sets
  `migration_replace_target_data`) it ends without failing, and the summary says so. That variable also lets a run go on
  without a container.
- With data replaced on request, a snapshot of it is taken first (`.before-migration-<time>`), and the old `dump.rdb`
  is copied (`.backup-<time>`). Nothing removes either. A Redis that does not stop is started again and the run ends.
- The dump is transferred to the database host under the name of the run (`redis-dump-<time>.rdb`) and that transfer
  copy is removed when the import has ended, however it ended.
- Before Redis is stopped the dump is checked with `redis-check-rdb`: one it does not accept refuses the import like
  the rows above, with the tool's exit code and none of its output. Where the tool is not on the database host, the import goes on and the summary says that the dump was
  not checked.
- From the replacement of the data file to the loaded data, a step that fails puts the `.backup-<time>` copy back
  (copied beside the data file, then renamed), starts Redis and ends the run with an error that says which data Redis
  runs on (where there was no data file, the imported one is removed). If that fails too, the error names the copy.
  Where this run took a `.before-migration-<time>` snapshot, both errors name it: it is the file to go back to where
  Redis saves nothing as it stops. `migration_redis_optional` does not change this.
- After the import the number of keys is compared with what `redis-check-rdb` counts in the dump. The summary says when
  it was not compared.
- The old append-only file is copied to the database host's migration folder and is not put into Redis's directory.

### Recovery Procedures

```bash
# Full system restore
./utils/restore.sh --full --from-backup=/path/to/backup

# Service-specific restore
./utils/restore.sh --redis --from-backup=/path/to/redis-backup
```

## Troubleshooting

### Common Issues

1. **Deployment Machine Connectivity**:
   ```bash
   # Test network connectivity
   ansible all -m ping

   # Check firewall rules
   ansible all -m command -a "ufw status"
   ```

2. **Service Dependencies**:
   ```bash
   # Check service dependency tree
   systemctl list-dependencies autobot-backend
   ```

3. **Performance Issues**:
   ```bash
   # Monitor resource usage
   ansible all -m command -a "htop -n 1"
   ansible all -m command -a "free -h"
   ```

### Log Analysis

```bash
# Search logs across all deployment machines
./utils/search-logs.sh "error" --last-24h

# Performance monitoring
./utils/monitor-performance.sh --duration=1h
```

## Security

### Network Security
- Internal network isolation (your deployment's subnet)
- Windows Firewall protection
- No direct internet exposure

### Machine Security
- UFW firewall on each role's machine
- SSH key-based authentication
- Regular security updates via Ansible

### Application Security
- Service-specific user accounts
- File permission restrictions
- Encrypted inter-service communication

## Maintenance

### Regular Updates

```bash
# System package updates
ansible all -m apt -a "upgrade=yes update_cache=yes" --become

# AutoBot application updates
./deploy.sh --services --skip-data
```

### Performance Tuning

```bash
# Optimize database performance
ansible database -m command -a "redis-cli CONFIG SET save '60 1000'"

# Adjust service resource limits
# Edit the unit templates and redeploy. The backend unit's single source of
# truth is roles/backend/templates/autobot-backend.service.j2 (#10005);
# other units live in templates/systemd/ and roles/*/templates/.
```

## Migration Timeline

1. **Phase 1** (30 minutes): Machine preparation and base system setup
2. **Phase 2** (45 minutes): Service installation and configuration
3. **Phase 3** (20 minutes): Data migration from Docker
4. **Phase 4** (15 minutes): Service startup and health checks
5. **Phase 5** (10 minutes): Validation and testing

**Total Deployment Time**: ~2 hours for complete migration

## Support & Documentation

- **Playbook Documentation**: See individual role README files
- **Configuration Reference**: Check `group_vars/` files for all options
- **Troubleshooting Guide**: See `docs/troubleshooting.md`
- **Performance Tuning**: See `docs/performance.md`

---

**Next Steps After Deployment:**

1. Verify all services are healthy
2. Update DNS entries if needed
3. Configure backup schedule
4. Set up monitoring dashboards
5. Run load testing to validate performance
