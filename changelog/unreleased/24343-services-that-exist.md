---
type: fix
scope: slm
issue: 24343
---
The native services playbook no longer installs services that start a program which does not exist. It installs the NPU worker through the role the normal deploy uses, and on the AI node it installs Ollama only: the AI Stack service comes from the ai-stack role, on a node that also has the backend.
