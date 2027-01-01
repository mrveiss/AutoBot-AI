---
type: fix
scope: backend
issue: 24522
breaking: false
---
The `strategy` of `POST /orchestrator/workflow/execute` is now followed. Where the plan's dependencies do not allow it, the planner's strategy is kept, and `details.strategy_request` in the answer gives `asked`, `used` and `reason`. An unknown strategy, which was accepted and ignored before, is refused with a 422 that names the known ones.
