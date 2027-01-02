---
type: fix
scope: slm
issue: 23541
---
A test now compares the groups the shipped playbooks target or index with the groups the generated inventory defines. The one that was missing, `vnc_nodes`, is there as an empty group.
