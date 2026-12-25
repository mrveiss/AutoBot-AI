---
type: security
scope: slm
issue: 23659
---
Node commands (`cat`, `head`, `tail`) now refuse every file the shared secret classifier refuses, including `.env.local`, `credentials.json`, keystores and files under `.ssh` or `.kube`, and a bare name such as `.env` is judged too. A path written with a leading `//` no longer passes the blocked directories. Public certificates (`.crt`, `.cert`) are now readable. The shared classifier also treats `*.secret`, `*.passwd`, `*.password`, `*.credentials`, `*.token`, `*.htpasswd`, `*.netrc`, `authorized_keys` and `known_hosts` as secrets, so the admin file browser, the file-server crawler and the read-only command check refuse them too.
