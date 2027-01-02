---
type: fix
scope: ansible
issue: 24034
---
The Ansible collections file can be installed again: `ansible-galaxy` refused all of it because of one unknown section, and it also listed roles nothing used. It now lists every collection the playbooks use, and community.general stops before the release that needs a newer Ansible. The CI tests with a real Ansible take that collection from its git repository, so they no longer depend on the public Galaxy server.
