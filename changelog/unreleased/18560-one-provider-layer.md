---
type: refactor
scope: llm
issue: 18560
---
The page that proposes regions for data extraction asks the configured language model through the same service as chat, and says so clearly when no usable answer is available or the model cannot read images. An image is sent only to a local model or to the external provider the user selected.
