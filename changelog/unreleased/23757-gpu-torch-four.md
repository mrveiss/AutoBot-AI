---
type: fix
scope: install
issue: 23757
---
A GPU host installs `torchaudio` and `torchcodec` from the same CUDA index as `torch` and `torchvision`.
