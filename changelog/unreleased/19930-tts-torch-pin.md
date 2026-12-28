---
type: fix
scope: slm
issue: 19930
---
Provisioning a speech worker installs the torch version `constraints/shared.txt` pins: the CUDA build on a node with an NVIDIA card, the CPU build otherwise. An AutoBot update now does the same for an existing speech worker: with a usable NVIDIA card the first time is a download of about 3 GB (estimated), packages that already fit are left alone without contacting the index, free disk space is checked first, and a failed update puts the previous packages back and is named in the update's summary. The worker is restarted when torch changes, a node whose index cannot be reached keeps a torch that imports, and `pocket-tts` is pinned to one version.
