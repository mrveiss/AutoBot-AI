---
type: fix
scope: slm
issue: 19930
---
Provisioning a speech worker installs the torch version `constraints/shared.txt` pins: the CUDA build on a node with an NVIDIA card, the CPU build otherwise. Updating a node does not change its packages. The worker is restarted when torch changes, a node whose index cannot be reached keeps a torch that imports, and `pocket-tts` is pinned to one version.
