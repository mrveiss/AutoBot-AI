---
type: security
scope: memory
issue: 16701
---
The external memory search over stored conversations returns only the caller's own, like the search page, and needs an identified caller. No call reads across users any more (#16727).
