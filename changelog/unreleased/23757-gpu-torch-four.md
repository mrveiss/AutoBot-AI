---
type: fix
scope: install
issue: 23757
---
A GPU host installs `torchaudio` and `torchcodec` from the same CUDA index as `torch` and `torchvision`. The software update does the same on a server that is already installed, when the four are not one build; if the download or the new packages fail there, the previous ones are kept and the update's summary says so.
