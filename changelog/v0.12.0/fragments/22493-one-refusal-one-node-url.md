---
type: fix
scope: backend
issue: 22493
---
The backend answers a duplicate user with the shared text, reaches the SLM's command and skill routes behind nginx too, and checks the SLM's certificate there. The SLM app no longer holds a list of hosts of its own. The web server files of an SLM that runs alone serve those routes under the same address.
