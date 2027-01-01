---
type: refactor
scope: shared
issue: 22153
---

Addresses of AutoBot's own services are built by one helper or by the configuration's URL properties. With backend TLS on, the terminal tool's backend reads, one health-endpoint list and three debug scripts now use HTTPS and the TLS port.
