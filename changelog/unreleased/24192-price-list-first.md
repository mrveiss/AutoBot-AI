---
type: fix
scope: pricing
issue: 24192
---
The backend reads its price list first when it starts, and a cost that arrives before that is charged instead of refused.
