---
type: fix
scope: slm
issue: 24343
---
The native services playbook no longer installs services that start a program which does not exist. It installs the NPU worker through the role the normal deploy uses, and on the AI node it installs Ollama only: the AI Stack service comes from the ai-stack role, on a node that also has the backend. Its browser service gets the packages it requires, and its virtual display is a service of its own. The tags `frontend` and `npu` select their plays, and an NPU worker's account joins the node's `render` and `video` groups. Its source copies take the code source folder, as the other playbooks do, without built files; settings, key and data files stay on the controller.
