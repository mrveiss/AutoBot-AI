---
type: fix
scope: backend
issue: 18055
---
A codebase analysis is no longer ended by its own watchdog while it saves what it found. One write to the vector store is now small enough to report progress inside the watchdog window (500 items with the defaults), the removal of a source's previous results reports progress too, and a phase change is saved where the watchdog reads it. A run that stops reporting, or whose progress can no longer be read, is still killed after the progress window. The hard timeout (`AUTOBOT_INDEXING_HARD_TIMEOUT`) is now only the absolute maximum of a run, 24 hours by default instead of 30 minutes. A new setting, `AUTOBOT_INDEXING_MIN_WRITE_RATE` (default 5 items a second), sizes one write.
