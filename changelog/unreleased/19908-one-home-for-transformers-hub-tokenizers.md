---
type: chore
scope: dependencies
issue: 19908
---
The transformers, huggingface-hub and tokenizers versions are stated once, in constraints/shared.txt; only the Windows NPU worker keeps its own transformers pin until it is proven on an NPU host. The Linux NPU worker no longer installs optimum, which it did not use.
