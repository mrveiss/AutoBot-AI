---
type: fix
scope: security
issue: 23300
---
A network download piped into a shell or interpreter (`curl ... | bash`, `wget ... | sh`, `... | python -`) is now refused. Saving a download and running it in a second step keeps its earlier rating.
