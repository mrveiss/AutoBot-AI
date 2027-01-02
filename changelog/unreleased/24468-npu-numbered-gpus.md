---
type: fix
scope: npu
issue: 24468
---
On a machine with several GPUs the Windows NPU worker knows `GPU.0` and `GPU.1` as GPUs. A worker with numbered GPUs and no NPU reports itself as available, and a device priority or workload setting of `GPU` finds a numbered one. The name shown stays the exact one.
