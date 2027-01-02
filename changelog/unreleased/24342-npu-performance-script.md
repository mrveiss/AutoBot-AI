---
type: fix
scope: npu
issue: 24342
---
The NPU performance script sends its requests in the form the Windows worker's routes take, and counts an answer as a measurement only when the worker confirms that a model computed it. The worker's quick start shows the same requests, and the hybrid deployment guide lists no chat model for the worker.
