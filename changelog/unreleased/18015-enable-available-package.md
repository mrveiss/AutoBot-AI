---
type: fix
scope: plugins
issue: 18015
---
A disabled package that is not loaded now says it is disabled and offers Enable, where it only offered a load that was refused. Unloading a package shows what the server said about it. The button that loads a package shows its label again. A load that fails keeps its error on the page.
