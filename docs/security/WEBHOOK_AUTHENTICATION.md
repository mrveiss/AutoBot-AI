# Webhook Authentication Security (GH#9657)

## Overview

AutoBot webhooks implement fail-closed authentication to prevent unauthorized request processing. This document describes the security requirements and implementation for all webhook endpoints.

## Security Principle: Fail-Closed Authentication

**Fail-closed** means that when authentication cannot be performed (e.g., secret not configured), the system REJECTS the request rather than processing it.

**Fail-open** (❌ INSECURE) would mean processing the request when authentication fails — this was the vulnerability fixed in GH#9657.

## Webhook Endpoints

### 1. Telegram Bot Webhook (`/api/telegram/webhook`)

**Purpose:** Receives incoming messages from Telegram servers.

**Authentication Method:** Custom header validation

**Configuration:**
```bash
# Stored in Redis via /api/telegram/config endpoint
# Retrieved via get_telegram_webhook_secret()
```

**Authentication Header:**
```
X-Telegram-Bot-Api-Secret-Token: <secret_token>
```

**Security Behavior:**

| Condition | HTTP Status | Behavior |
|-----------|-------------|----------|
| Secret not configured | `503 Service Unavailable` | Fail-closed — reject request |
| Header missing | `401 Unauthorized` | Reject request |
| Header invalid | `403 Forbidden` | Reject request |
| Header valid | `200 OK` | Process webhook |

**Implementation:** `autobot-backend/api/telegram_bot.py` — `verify_telegram_secret`,
declared as a route dependency (`dependencies=[Depends(verify_telegram_secret)]`)
so it runs *before* FastAPI parses the body.

```python
async def verify_telegram_secret(request: Request) -> None:
    stored_secret = await get_telegram_webhook_secret()
    if not stored_secret:
        logger.error("Telegram webhook secret not configured - failing closed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook authentication not configured",
        )

    request_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
    if not request_secret:
        logger.warning("Telegram webhook authentication failed - missing secret header")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication header",
        )

    if not secrets.compare_digest(request_secret, stored_secret):
        logger.warning("Telegram webhook authentication failed - invalid secret token")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
```

Two properties this shape guarantees (#13162):

- **Authentication precedes body validation.** While the check lived inside the
  handler, an unauthenticated caller whose body FastAPI rejected received a
  `422` schema error instead of `503`/`401` — a payload-schema oracle available
  without credentials. As a dependency it fails closed for any body.
- **Constant-time comparison.** `secrets.compare_digest` replaces `!=`, which
  short-circuits on the first differing byte and leaks the secret to a timing
  oracle. This matches the AlertManager webhook.

### 2. AlertManager Webhook (`/api/webhook/alertmanager`)

**Purpose:** Receives alerts from Prometheus AlertManager.

**Authentication Method:** Shared secret, sent as a bearer token

**Configuration:** `ALERTMANAGER_WEBHOOK_SECRET` in the backend's environment. The SLM generates it and deploys deliver it (see
[AlertManager Webhook Setup](#alertmanager-webhook-setup)).

**Authentication Header:**
```
Authorization: Bearer <secret_value>
```

A sender that can set its own headers may use `X-AlertManager-Secret: <secret_value>` instead. Alertmanager 0.26.0, the
release we install, cannot.

**Security Behavior:**

| Condition | HTTP Status | Behavior |
|-----------|-------------|----------|
| ALERTMANAGER_WEBHOOK_SECRET not set | `503 Service Unavailable` | Fail-closed — reject request |
| Header missing | `401 Unauthorized` | Reject request |
| Header invalid | `403 Forbidden` | Reject request |
| Header valid | `200 OK` | Process webhook |

**Implementation:** `verify_alertmanager_secret` in `autobot-backend/api/alertmanager_webhook.py`, a route dependency, so it
runs before the body is validated. The comparison is constant-time.

## Deployment Requirements

### Telegram Webhook Setup

1. Configure bot token via `/api/telegram/config` endpoint (requires admin auth)
2. Secret is auto-generated (32-byte URL-safe token) and registered with the Telegram API
3. Once Telegram has accepted it, the secret is stored in Redis (encrypted) together with the token and the ingest mode; they are never stored in part. When storing fails, it is not known whether the new ones were saved: save again
4. Telegram servers include the secret in `X-Telegram-Bot-Api-Secret-Token` header

### AlertManager Webhook Setup

On hosts the SLM deploys, the SLM generates and delivers the secret (#23809):

1. The SLM generates `alertmanager_webhook_secret` once at startup and keeps it in its secret store.
2. A deploy or update started from the SLM writes it to the backend's environment, and on a host where the monitoring role
   installed Alertmanager to a file only root and the `alertmanager` group can read.
3. The run then posts an empty alert group to the webhook and fails when the backend refuses it. The check is skipped when
   `autobot_restart_services` is false.

After a first install, or the first update to a release with this feature, run one more update from the SLM: the secret is
generated when the new SLM starts, after that run began. For that reason an update, and `deploy-slm-manager.yml`, never fail
on a missing secret. They print a message saying which side lacks it; a wrong secret still fails them. `deploy-monitoring.yml`
fails on both.

When Alertmanager runs on another host than the backend, the secret is sent only after the backend's certificate verifies.
The monitoring role verifies it against the fleet CA (`ca-cert.pem` in the node's certificate directory), or against the
system's CAs where that file is missing. The certificates that nodes get by default do not verify yet (#23858), so such an
install delivers no alerts until the backend has a certificate that names its address and is signed by that CA. An update
and `deploy-slm-manager.yml` print what is missing; `deploy-monitoring.yml` fails. An edited `alertmanager.yml` that sets
`insecure_skip_verify` gets no secret from an update on such a host.

The secret may hold letters, digits and `. _ ~ + / -`, with `=` at its end. A deploy refuses other characters, because the
backend and Alertmanager would read them differently.

A deploy replaces an `ALERTMANAGER_WEBHOOK_SECRET` set by hand in the backend's environment. To choose the value, set
`alertmanager_webhook_secret` in the SLM Secrets UI.

An update keeps an `alertmanager.yml` that was edited on the host and still updates the secret file, so a config that names
that file keeps working after the secret is rotated. An update without restarts leaves the secret file as it is, because the
backend reads a new secret only when it restarts. After you restart the backend yourself, run an update with restarts, or
the backend refuses the old secret. An Alertmanager the monitoring role did not install is left alone and not
checked. Installing with the role again (`monitoring_install_alertmanager=true`) replaces an edited config and leaves a backup
next to it.

For an Alertmanager you maintain yourself, put the backend's `ALERTMANAGER_WEBHOOK_SECRET` in a file Alertmanager can read and
name that file:

```yaml
# alertmanager.yml
receivers:
  - name: 'autobot-alerts'
    webhook_configs:
      - url: 'https://<backend-host>:8443/api/webhook/alertmanager'
        http_config:
          authorization:
            credentials_file: '/etc/alertmanager/autobot-webhook-secret'
          follow_redirects: false
          tls_config:
            ca_file: '/etc/alertmanager/autobot-ca.pem'  # a copy of the CA that signed the backend's certificate
```

## Security Testing

Comprehensive tests in `autobot-backend/api/webhook_authentication_security_test.py`:

- ✅ Fail-closed when secret not configured (503)
- ✅ Reject when header missing (401)
- ✅ Reject when header invalid (403)
- ✅ Accept when header valid (200)
- ✅ Regression tests to prevent re-introduction of fail-open vulnerability

## Threat Model

### Attacks Prevented

1. **Unauthenticated Webhook Injection**
   - Attacker forges Telegram/AlertManager payloads
   - Prevented by: Required authentication headers

2. **Misconfiguration Exploitation**
   - Webhook deployed without secret configured
   - Prevented by: Fail-closed behavior (503 response)

3. **Replay Attacks**
   - Attacker captures and replays valid webhook
   - Mitigation: Secrets should be rotated regularly (Telegram auto-rotates)

### Known Limitations

1. **No Rate Limiting**
   - Failed authentication attempts are not rate-limited
   - Future enhancement: Add rate limiting per IP/source

2. **No Timestamp Validation**
   - Webhooks don't validate request timestamps
   - Replay attacks are possible within secret rotation window

3. **Secrets in Transit**
   - Secrets transmitted in HTTP headers (HTTPS required)
   - Deployment requirement: TLS/HTTPS for webhook endpoints

## Incident Response

### If Webhook Secret is Compromised

**Telegram:**
1. Regenerate via `/api/telegram/config` with new bot token or webhook URL
2. Old secret becomes invalid immediately
3. Monitor Redis logs for unauthorized attempts

**AlertManager:**
1. Update `alertmanager_webhook_secret` in the SLM Secrets UI
2. Run an update of the backend and monitoring nodes from the SLM; alerts are refused until both have it
3. Audit logs for timeframe when secret was compromised

### Monitoring

Check logs for authentication failures:

```bash
# Telegram webhook auth failures
grep "Telegram webhook authentication failed" /var/log/autobot/backend.log

# AlertManager webhook auth failures
grep "AlertManager webhook authentication failed" /var/log/autobot/backend.log

# Misconfiguration (fail-closed)
grep "webhook secret not configured" /var/log/autobot/backend.log
```

## Compliance

- **CWE-285:** Improper Authorization (FIXED)
- **CWE--306:** Missing Authentication for Critical Function (FIXED)
- **OWASP A07:2021:** Identification and Authentication Failures (MITIGATED)

## References

- GitHub Issue: #9657 - security(llc): GitHub webhook authentication fails open when secret unset
- Original vulnerability: Telegram webhook returned 200 OK when secret unset
- Security fix: Fail-closed authentication with comprehensive test coverage
- Related: MVA-2074 (Telegram webhook security requirement)
