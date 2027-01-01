---
type: refactor
scope: ansible
issue: 24502
---
The backend unit is rendered by the backend role only, its memory shares are stated once, and `playbooks/health-check.yml` is the one health check: it now also reports the SLM agent, the TLS certificates and the fleet Redis.
