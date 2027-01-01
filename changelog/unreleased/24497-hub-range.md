---
type: fix
scope: deps
issue: 24497
---
The AI stack and NPU worker images ask for `huggingface-hub>=2.6.0,<3.0`, which the transformers they require accepts. Before, pip found no set of versions, so neither an update nor a new installation could install the AI stack packages. A check now fails when a requirements file holds a huggingface-hub range that its transformers range excludes.
