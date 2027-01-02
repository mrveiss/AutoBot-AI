---
type: fix
scope: slm
issue: 24399
---
Applying the speech worker's settings with the watermark on now checks the torch version in the worker's venv before installing anything. Where it is not the version `constraints/shared.txt` pins, nothing is installed, the running worker is left as it is, and the TTS Worker page names the node and what to do. A failed Apply of the speech worker or language model settings no longer shows "Apply complete".
