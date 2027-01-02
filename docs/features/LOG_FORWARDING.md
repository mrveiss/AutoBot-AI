# Log Forwarding

**Author**: mrveiss
**Copyright**: © 2025 mrveiss

## Overview

AutoBot can send its log lines to logging systems an administrator names. Nothing leaves the host by default: a
line is sent only once an enabled destination with an address has been saved and forwarding has been started (or
auto-start switched on). The screen is **Settings → Log Forwarding** in the administration console.

## What is forwarded

| Source | Name at the destination |
|--------|-------------------------|
| `backend.log`, `frontend.log`, `system.log` in the application log directory (`AUTOBOT_LOGS_DIR`) | `Backend-File`, `Frontend-File`, `System-File` |
| AutoBot containers, when Docker is reachable | `Docker-<container>` |

Only lines written after forwarding starts are sent; rotated files are followed, and a container started later is
picked up within 30 seconds. Credentials are masked in every line and its properties before a destination sees them
(`autobot_shared/secret_redaction.py`). A private key block is masked from its `BEGIN` to its `END` line, however long
it is; where a block opens, one marker says that lines are missing. A block whose `END` line never comes masks that
file or container until forwarding is stopped and started again. Whether forwarding starts inside a block is judged
from the last 64 KiB of a file or the last 1000 lines of a container: a block that began before that is not
recognised. Of a line over 64 KiB only the start is sent, with a marker saying
so. A line that cannot be processed is skipped and counted in the backend log.

## Destinations

| Type | Address | Notes |
|------|---------|-------|
| `seq` | URL | CLEF to `/api/events/raw`; optional API key |
| `elasticsearch` | URL | Bulk API, index `{index}-YYYY.MM.DD`; optional user and password |
| `loki` | URL | Push API, labels `source` and `level`; optional user and password |
| `webhook` | URL | POST of `{"logs": [...], "source": "AutoBot", "timestamp": ...}`; optional bearer key |
| `syslog` | `host:port` (port 514 when none is given) | `udp`, `tcp` or `tcp_tls`; TCP uses octet counting |
| `file` | `file_path` | JSON lines below `<log directory>/forwarded/`; no rotation of its own |

Each destination has a minimum level (`Debug`, `Information`, `Warning`, `Error`, `Fatal`), a batch size and
timeout, a retry count and delay, and a scope: `global`, or `per_host` with host names (`*` wildcards).

A scope or syslog protocol other than the ones named here is refused. A destination whose saved settings hold one
is not used, and its last error says which; the others go on. Save a known value to use it again (the screen has no
scope field: remove the destination and add it anew).

An `elasticsearch` bulk answer can refuse single entries: those count as failed and are not sent again. When it
refuses all of them, the batch is retried. An answer that does not say what was taken counts the batch as failed.

A syslog record is one line: newlines in a message become spaces. A UDP record over 65507 bytes is cut.

A test of a `webhook` sends one real test line, as a webhook has no health check. A destination shows as not
healthy, with no error, until something has been sent to it or it has been tested.

In an answer the user name, password, every query value and the fragment of a URL are masked; a path is shown as
saved, so a token written into a path is visible to administrators. An update that sends a masked key, password or
unchanged masked URL keeps the stored one. A URL that was edited and still holds the mask is refused: enter it whole.

## Which addresses are allowed

The HTTP types (`seq`, `elasticsearch`, `loki`, `webhook`) go through the guarded HTTP client, with the policy for
an operator-configured host:

- public addresses are allowed;
- private network addresses need `AUTOBOT_CONNECTOR_PRIVATE_NETWORK_EGRESS=true` (off by default);
- loopback and link-local addresses are refused, and redirects are not followed.

Syslog is not HTTP: private and loopback servers are allowed, link-local and cloud metadata addresses are not. With `AUTOBOT_DISABLE_EXTERNAL_APIS` on, a public
address is refused for every type.

## When a destination is down

Each destination has its own queue of at most `AUTOBOT_LOG_FORWARDING_QUEUE_SIZE` lines (default 10000). A batch
is retried as configured and then dropped; lines past a full queue are dropped. Both count as failed. One connect
or send takes at most `AUTOBOT_LOG_FORWARDING_SEND_TIMEOUT_S` seconds (default 10). Stopping sends what is queued,
once, within that time; lines given up then count as failed.

## Start, stop and auto-start

Start and Stop are saved in the settings file and hold until changed, whether made on the screen or on the command
line. A restart of one backend worker process changes neither: after Stop, nothing is sent again until Start.

After a restart of the backend service, forwarding runs only when auto-start is on, whatever was started or stopped
before. With auto-start off, press Start again. This also replaces a command-line Start or Stop made while the
backend was down, or before its first worker had finished starting.

Removing or disabling the last destination that applies to this host, or emptying its address, switches forwarding
off in the same save. A destination saved later sends nothing until Start. The answer to that change says so.

**A Stop that cannot be saved** (full or unwritable data directory, unreadable settings file): the worker that took
it sends nothing, holds the forwarding lock as soon as it is free so that no other takes over, and saves the Stop as
soon as it can. This lasts only as long as that worker: if it ends before the save, the saved state still says on, so
press Stop again once the file can be written. If another worker was the one forwarding, it goes on until the Stop is saved, unless the file cannot be read, when no
worker forwards. The answer and the screen say that the Stop was not saved. While it is not saved the status can
still say running.

## Several backend worker processes

The worker processes share one settings file, and only one of them forwards. A start, stop or change made through
any of them reaches the others within about a second, and if the forwarding worker dies another takes over. Lines
written in between are not sent.

The forwarding worker writes its counters, queue size and each destination's health to `log_forwarding.status.json`
beside the settings, when they change and at most every 5 seconds, so every worker answers with the same numbers.
Counters start at zero when another worker takes over. The result of a test run by any worker is written there too;
the newer of the test and the last send is shown. With nobody forwarding, no counters are shown, and health and
last error are those of the last test.

## Settings file

`<data directory>/log_forwarding.json` (`AUTOBOT_DATA_DIR`), readable by the service user only. It holds the
destinations' credentials in clear text; their storage is tracked in
[#22635](https://github.com/mrveiss/AutoBot-AI/issues/22635). API answers never contain a credential or a part of
one. A file that cannot be read is left untouched and saving is refused. An enabled `file` destination with a path
outside `forwarded/` (possible only in an older or hand-edited file) can be saved once it is disabled. A file left by the former command line
script (`log_forwarding.json` under `autobot-infrastructure/shared/config/`) is not read: copy it to the data
directory to keep it.

## Command line

In the backend's directory, with the backend's environment (virtual environment and `.env`):

```bash
python -m services.log_forwarding.cli --list
python -m services.log_forwarding.cli --add-syslog collector.example:6514 --syslog-protocol tcp_tls
python -m services.log_forwarding.cli --add-seq https://seq.example
python -m services.log_forwarding.cli --test-destinations
python -m services.log_forwarding.cli --start
```

Run it as the user the backend service runs as: the settings file and its lock files are that user's. It edits the
same settings file as the screen. `--start` refuses when forwarding is already running; otherwise it marks
forwarding as started. If a backend worker takes the forwarding first, the command says so and ends, and forwarding
stays on; if the command forwards itself, interrupting it saves a Stop. Certificates are verified unless `--no-ssl-verify` is given.

## API Reference

All endpoints need an administrator.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/log-forwarding/destinations` | List all destinations |
| POST | `/api/log-forwarding/destinations` | Create destination |
| GET | `/api/log-forwarding/destinations/{name}` | One destination |
| PUT | `/api/log-forwarding/destinations/{name}` | Update destination |
| DELETE | `/api/log-forwarding/destinations/{name}` | Delete destination |
| POST | `/api/log-forwarding/destinations/{name}/test` | Test connectivity |
| POST | `/api/log-forwarding/test-all` | Test all destinations |
| GET | `/api/log-forwarding/status` | Get service status |
| POST | `/api/log-forwarding/start` | Start forwarding |
| POST | `/api/log-forwarding/stop` | Stop forwarding |
| GET/PUT | `/api/log-forwarding/auto-start` | Read or set auto-start |
| GET | `/api/log-forwarding/destination-types` | List supported types |
| GET | `/api/log-forwarding/known-hosts` | List AutoBot hosts |

A destination body:

```json
{
  "name": "central-syslog",
  "type": "syslog",
  "url": "collector.example:514",
  "syslog_protocol": "udp",
  "min_level": "Information",
  "scope": "global",
  "enabled": true
}
```

A test answers `{"name": ..., "healthy": ..., "last_error": ..., "message": ...}`.

## TLS for syslog

Use `tcp_tls` on untrusted networks. `ssl_ca_cert` names the CA to verify against; `ssl_client_cert` and
`ssl_client_key` together enable mutual TLS. Each must be a readable file, without `..` in its path. TLS below 1.2
is refused. Turning `ssl_verify` off accepts any server certificate.

## Troubleshooting

1. **Not started:** no enabled destination has an address (a URL, or a file path) that applies to this host.
2. **"refused by the egress policy":** see *Which addresses are allowed*.
3. **Nothing arrives:** check the minimum level, that the destination is enabled and applies to this host, and its
   failed count and last error.
4. **Certificate errors:** check the CA path and the certificate's validity.

## Files

| File | Purpose |
|------|---------|
| `autobot-backend/services/log_forwarding/` | The forwarder and its command line |
| `autobot-backend/api/log_forwarding.py` | REST API endpoints |
| `autobot-slm-frontend/src/views/settings/admin/LogForwardingSettings.vue` | Settings screen |

## Related

- [Logging Standards](../developer/LOGGING_STANDARDS.md) - Application logging guidelines
- [Infrastructure Deployment](../developer/INFRASTRUCTURE_DEPLOYMENT.md) - VM architecture
- [SSOT Configuration](../developer/SSOT_CONFIG_GUIDE.md) - Centralized configuration
