---
type: security
scope: browser
issue: 16562
---
Every browser that AutoBot starts now connects through a local proxy that applies the address rules to each connection, redirects and sub-resources included. A public page reaches public addresses only; an internal page opened by an administrator reaches loopback and private addresses only. If the proxy cannot start, no page loads and the browser worker reports unhealthy, which stops an update at that node.
Existing browser containers have to be recreated once with `docker compose up -d`. The older browser VNC setup scripts and the systemd unit that belongs to them now stop with a message.
