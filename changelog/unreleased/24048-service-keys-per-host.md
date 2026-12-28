---
type: fix
scope: ansible
issue: 24048
---
A machine that runs several services gets, checks and rotates the key of each of them. Before, two names were joined into one that has no key, a rotation handled only the first, and a machine without such a service could stop the play with a newer Ansible. No part of a key is written to a log or to the output of a run.
