---
type: fix
scope: backend
issue: 18055
---
A codebase analysis is no longer ended by its own watchdog while it saves what it found. One write to the vector store is now small enough to report progress inside the watchdog window (500 items with the defaults), the removal of a source's previous results reports progress too, a phase change is saved where the watchdog reads it, and the hard timeout grows with the number of items the run has to write. A write that stops reporting is still killed. A new setting, `AUTOBOT_INDEXING_MIN_WRITE_RATE` (default 5 items a second), sizes both.
