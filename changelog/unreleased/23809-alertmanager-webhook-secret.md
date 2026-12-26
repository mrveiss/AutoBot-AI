---
type: fix
scope: monitoring
issue: 23809
---
Alerts from the Alertmanager that the monitoring role installs now reach the backend, which refused every one of them because the installed config sent no secret. The SLM generates the secret and delivers it to both sides, and an install fails when the backend refuses the webhook. On hosts where the role already installed Alertmanager, run two updates from the SLM: the first installs the SLM that generates the secret, the second delivers it. An update keeps an `alertmanager.yml` that was edited on the host, so one that does not name the secret file yet needs it added by hand (docs/security/WEBHOOK_AUTHENTICATION.md). The secret goes over the network only after the backend's certificate verifies. The certificates that nodes get by default do not (#23858), so an install with Alertmanager and the backend on different hosts still gets no alerts, as before. An `ALERTMANAGER_WEBHOOK_SECRET` set by hand is replaced; set `alertmanager_webhook_secret` in the SLM Secrets UI to keep your own value.
