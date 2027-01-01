---
type: fix
scope: slm
issue: 24560
---
Lines in the SLM's application log viewer have their time. Lines that open with a bracket, as the task queue's workers write them, are read, and a line without a time shows "after" and the time of the line before it, so an old traceback leaves the list together with its error. Times are read in the node's own time zone with its clock changes, no longer as UTC.
