---
type: fix
scope: slm
issue: 23757
---
A server with an NVIDIA graphics card gets torch and torchvision from the package index for CUDA 13.2. The earlier default, for CUDA 13.0, does not offer the torchvision version this release is pinned to.
