---
type: perf
scope: analytics
issue: 24663
---

Code Quality reads a source's findings through the same shared read as the Problems list and the report: requests that arrive while it runs share it, each file is looked up once, and the filtering and scoring run off the event loop. The figures can change: as in the Problems list, a finding whose file the source no longer holds is not counted, and one defect at one location counts once.
