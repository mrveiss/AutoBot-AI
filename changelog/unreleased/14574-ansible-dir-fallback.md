---
type: fix
scope: slm
issue: 14574
---
When neither the code checkout nor the installed copy holds an Ansible directory, starting a playbook now fails at once and names both places it looked, instead of failing later on a path nobody chose.
