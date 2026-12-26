---
type: fix
scope: ansible
issue: 23870
---
`deploy.sh --patch-dependencies` and `--patch-dependencies-check` now refuse and point to the SLM updater. The option installed nothing on some nodes and could leave the backend stopped. The four minimum versions only it knew are in `constraints/shared.txt`, which the updater applies.
