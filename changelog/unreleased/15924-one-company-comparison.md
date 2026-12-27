---
type: refactor
scope: company-os
issue: 15924
---
The services, tools and agent routes of Company OS compare a row's company with the caller's in one shared function, and a test keeps new hand-written comparisons out. Behaviour is unchanged.
