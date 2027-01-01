---
type: refactor
scope: tests
issue: 23024
---
Test code walks Ansible tasks only with `testkit/ansible_tasks.py`, which also refuses an include that names no task file; a guard fails on a new hand-written walker.
