---
type: fix
scope: ansible
issue: 23867
---
`manage_services.yml` now starts, stops and restarts services. It accepted these actions and reported success without doing them. It also fails when a service could not be managed, and `status` shows the state of each service.
