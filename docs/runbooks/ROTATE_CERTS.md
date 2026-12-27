> **IP addresses** in this document use role placeholders (e.g. `<backend-ip>`). Replace with your actual VM IPs. See [VM_ROLES.md](../architecture/VM_ROLES.md) for role definitions.

# Runbook: Rotate TLS Certificates

**Issue #926 Phase 7** | Last updated: 2026-12-26

---

## Overview

This runbook describes how to rotate TLS certificates across the AutoBot fleet using the
`rotate-certs.yml` Ansible playbook. The rotation is zero-downtime for nginx nodes (graceful
reload) and causes a brief service restart on uvicorn-based nodes.

---

## Prerequisites

- Ansible control node has SSH access to all fleet VMs
- `autobot-slm-backend/ansible/` is the working directory
- Ansible inventory: `inventory/slm-nodes.yml`
- SLM server (.19) is reachable

---

## Quick Reference

```bash
# Check current cert expiry across entire fleet
cd autobot-slm-backend/ansible
ansible-playbook playbooks/rotate-certs.yml --tags check

# Rotate certs on all nodes
ansible-playbook playbooks/rotate-certs.yml -i inventory/slm-nodes.yml

# Rotate a single node only
ansible-playbook playbooks/rotate-certs.yml -i inventory/slm-nodes.yml --limit 02-Frontend
```

---

## Step-by-Step Procedure

### 1. Pre-flight: Check Current Expiry

```bash
cd autobot-slm-backend/ansible
ansible-playbook playbooks/rotate-certs.yml --tags check
```

This runs `openssl x509 -noout -enddate` on each node and shows the expiry date.
**No changes are made in check-only mode.**

### 2. Review the Rotation Plan

`rotate-certs.yml` rotates certificates in three sequential phases:
- **Phase 1** — SLM Server (.19): nginx + uvicorn restart
- **Phase 2** — Backend (.20, WSL): uvicorn restart only (no nginx)
- **Phase 3** — Frontend (.21): nginx graceful reload only

### 3. Execute Rotation

```bash
ansible-playbook playbooks/rotate-certs.yml -i inventory/slm-nodes.yml
```

Expected output per node:
- Old cert backed up as `server-cert.pem.bak`
- New self-signed cert generated (`openssl req -x509`)
- Nginx reloaded **or** uvicorn restarted
- New cert fingerprint displayed

### 4. Verify Rotation Succeeded

```bash
# Re-check expiry — should now show ~365 days
ansible-playbook playbooks/rotate-certs.yml --tags check

# Verify HTTPS connectivity
curl --insecure -v https://<slm-manager-ip>/ 2>&1 | grep "expire date"
curl --insecure -v https://<frontend-ip>/ 2>&1 | grep "expire date"
ssh autobot@<slm-manager-ip> "curl --insecure -v https://<backend-ip>:8443/api/health 2>&1 | grep 'expire date'"
```

### 5. Update SLM Cert Records (optional)

After rotation, run `setup-internal-ca.yml` with `--tags force` to regenerate CA-signed certs
AND update the SLM dashboard cert records:

```bash
ansible-playbook playbooks/setup-internal-ca.yml -i inventory/slm-nodes.yml --tags force
```

---

## Upgrading from Self-Signed to CA-Signed Certs

A normal update from the SLM's update page does this; no playbook has to be run by hand (#23858).
On each node the update:

1. Asks the SLM manager, which holds the fleet CA in `/etc/autobot/ca/`, to sign a new certificate for
   the node's existing private key. The key never leaves the node and does not change.
2. Copies the old certificate to `server-cert.pem.<UTC date and time>.<random>` beside it, puts the new
   one in place and reloads nginx. If the new certificate does not verify, or nginx does not accept it,
   the old one stays in use.
3. Puts the CA certificate at `/etc/autobot/certs/ca-cert.pem`, but only once every node has a
   certificate that the CA signed.

Two lines in the update summary show the result: **Certificates** says what happened to each node's
certificate, and **Fleet CA** names the nodes that others are still waiting for. Update those nodes, then
update the rest once more.

A certificate that AutoBot did not make, such as one from your own CA, is left alone, also when it is about to
expire: renew it yourself.

**`rotate-certs.yml` makes self-signed certificates.** Where the nodes have the CA, they refuse a node
that was rotated this way until an update has given it a certificate from the CA again. Run that update
right after the rotation.

---

## Rollback Procedure

If the new cert causes issues, restore the backup:

```bash
# On a specific node (example: SLM server)
ssh autobot@<slm-manager-ip> "sudo cp /etc/autobot/certs/server-cert.pem.bak /etc/autobot/certs/server-cert.pem && sudo systemctl reload nginx"
```

Or via Ansible:
```bash
ansible 00-SLM-Manager -i inventory/slm-nodes.yml -m shell \
  -a "cp /etc/autobot/certs/server-cert.pem.bak /etc/autobot/certs/server-cert.pem && systemctl reload nginx" \
  --become
```

The commands above restore the copy that `rotate-certs.yml` makes. An update keeps dated copies instead
(`server-cert.pem.<UTC date and time>.<random>`): use the name of the one you want in place of
`server-cert.pem.bak`. The private key is the same, so nothing else has to be restored. The next update
replaces the old certificate again.

---

## Automation: Pre-emptive Renewal

Every update renews a certificate from the fleet CA that expires within 30 days, so a fleet that is
updated regularly needs no separate job. The SLM backend logs a warning when a certificate is close to
its end; update that node.

The SLM dashboard Security > TLS Certificates page shows days-until-expiry for all nodes.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| nginx -t fails after rotation | New cert has wrong path | Check `/etc/autobot/certs/server-cert.pem` exists |
| Backend won't start after restart | asyncpg SSL key permissions | `chmod 600 /etc/autobot/certs/server-key.pem` |
| `SSL: CERTIFICATE_VERIFY_FAILED` | Self-signed cert, client validates | Use `--insecure` in curl or distribute CA cert |
| Phase 2 (Backend) takes >2 min | Backend has long startup time | Normal — it loads GPUSemanticChunker + ChromaDB |
| Cert shows wrong CN | `_cert_subject` variable wrong | Check `vars.yml` or group_vars for node |

---

## Related

- `rotate-ssh-keys.yml` — rotate SSH keys across the fleet
- `setup-internal-ca.yml` — generate CA and issue CA-signed certs
- `docs/runbooks/EMERGENCY_RECOVERY.md` — break-glass access procedures
- SLM Dashboard: Security > TLS Certificates
