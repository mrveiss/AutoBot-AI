---
type: fix
scope: security
issue: 23300
---
A network download piped into a shell or interpreter (`curl ... | bash`, `wget ... | sh`, `... | python -`) is now refused. Saving a download and running it in a second step keeps its earlier rating.
The same applies when the download arrives through `<(curl ...)`, `"$(curl ...)"`, backticks, `xargs` running a shell, or a `( )` or `{ }` group.
A line with more than 100 substitutions is not read: it is refused.
