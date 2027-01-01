---
type: refactor
scope: tests
issue: 23024
---
The Ansible task walkers of seven guard tests now come from `testkit/ansible_tasks.py`, which also refuses an include that names no task file.
