---
type: fix
scope: ansible
issue: 17854
---
Settings for the browser, frontend and Redis roles that an inventory may change now take effect there. Role `vars/` outranked them, so `headless_mode: true` for the browser node was silently ignored. A test fails when a role states a key in both `defaults/` and `vars/`.
