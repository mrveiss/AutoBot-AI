---
type: refactor
scope: backend
issue: 23842
---
Chat and the Knowledge base now load without Company OS or Codebase Analytics. The base names connection points instead of importing those modules, and each module declares what it provides in its own directory. With a module absent or unloadable its tools are unknown, its company checks refuse, and a broken one is logged as an error.
