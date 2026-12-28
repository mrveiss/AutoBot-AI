---
type: fix
scope: security
issue: 16665
---
When the chat assistant calls a knowledge tool on an administrator's behalf, it now reads and writes with that person's normal rules, not the administrator read-all. A knowledge search or statistics call that fails now says so instead of answering that nothing was found, and a resource subscription says that no notifications are sent yet.
