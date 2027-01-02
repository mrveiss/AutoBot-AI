---
type: feat
scope: slm
issue: 13766
---
The speech worker runs on the NVIDIA card when the node has one with enough free memory, and on the processor otherwise or when the card fails. Its health answer and startup log name the device. After it has left the card, it tries it again when `tts_gpu_retry_seconds` have passed. The worker's health answer and refusals no longer carry the text of its errors.
