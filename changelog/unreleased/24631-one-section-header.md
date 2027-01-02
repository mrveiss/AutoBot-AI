---
type: fix
scope: frontend
issue: 24631
---
Codebase Analytics: every section has the same header, with its buttons at the right in the same order. Refresh reads the stored result again and a new scan is a button of its own. A button that cannot be used says why, and a section shows that it is loading or that loading failed.
A section keeps its last result while it loads again and says a failure above it. Retry repeats what failed. "Refresh All" reads the stored results; the live timer reads the overview cards and statistics. After "Scan File" the findings lists and their export name the file.
