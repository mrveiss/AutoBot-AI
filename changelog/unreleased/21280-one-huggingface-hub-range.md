---
type: chore
scope: dependencies
issue: 21280
---
huggingface-hub and tokenizers have one shared range, and the text-to-speech role reads the hub range from constraints/shared.txt.
