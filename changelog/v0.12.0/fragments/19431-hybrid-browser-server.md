---
type: fix
scope: infra
issue: 19431
---
The hybrid-Docker deployment runs the same browser server as the other deployment paths, so backend browser calls and the health checks have a server that answers them. Its later plays also run with the install and source directories defined. Image builds copy only the sources they use, into a folder for the service account that is removed after the build, and the browser ports are published on the address the backend uses. The play waits until the server reports its browser connected, and no longer publishes a VNC port that nothing served.
