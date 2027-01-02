---
type: feat
scope: ansible
issue: 23858
---
Nodes verify each other's certificates. Once every node has a certificate from the fleet CA, each one gets the CA with its next update; until then the update summary names the nodes that are missing and why, and everything works as before. An update now also tells the backend about the CA; before, it took that setting out again. Prometheus always verifies a backend on another machine and sends it the scrape token only when it can. After this update, metrics from such a backend start again when the backend's node and then the monitoring node have been updated.
