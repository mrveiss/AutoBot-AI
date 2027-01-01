---
type: security
scope: slm
issue: 20248
---
Ansible playbooks now call the SLM with a short-lived service token instead of logging in with an administrator's user name and password. The token works only on the routes playbooks call. Run a playbook by hand on the SLM as its service user or with sudo. Until 2027-04-01 a run falls back to the password login when the SLM does not accept the token, and says so.
