---
type: fix
scope: backend
issue: 24549
breaking: false
---
When the planner compares several candidate plans, each one is now scored, so the best one is taken. A plan that could not be scored is logged as such and no longer counts as a score of zero, neither in the choice nor in the stored outcomes.
