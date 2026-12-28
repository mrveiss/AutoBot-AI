---
type: fix
scope: ansible
issue: 19134
---
`deploy-hybrid-docker.yml` is one YAML document, so Ansible no longer refuses to read it, and it uses the current Docker Compose module. The old module was removed from the collection.
