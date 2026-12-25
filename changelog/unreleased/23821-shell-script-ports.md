---
type: fix
scope: infrastructure
issue: 23821
---
Deployment and status scripts, and the noVNC service one of them installs, use the configured service ports. The frontend deploy scripts started the server on the configured port but stopped and checked it on 5173, `check_status.sh` always pinged Redis on its default port, and `install-slm.sh` wrote an nginx config with an unfilled backend address, which nginx refuses.
