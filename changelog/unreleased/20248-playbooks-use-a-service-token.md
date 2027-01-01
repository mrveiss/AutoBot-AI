---
type: security
scope: slm
issue: 20248
---
Ansible playbooks now call the SLM with a short-lived service token instead of logging in with an administrator's user name and password. The token works only on the routes playbooks call. Run a playbook by hand on the SLM host, as the SLM service user or with `sudo ansible-playbook`. An SLM process still running the previous version is logged in to with the password, and the run says so; that ends once it is restarted. The update-node playbook now says when it could not report to the SLM, and the backend sync playbook no longer prints a password in its login hint.
