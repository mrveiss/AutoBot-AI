---
type: fix
scope: npu
issue: 24440
---
The NPU workers say which tasks they take, and the backend sends no other: text tasks are not sent to the Windows worker, and vectors and searches are not asked of the container worker, which makes none. A request to load a model is signed, so the Windows worker accepts it, and a model's configuration sent with it reaches the code that loads it in the container worker, which dropped it without a word before; the Windows worker can apply none and refuses it. A model file is loaded from the model folder only.
