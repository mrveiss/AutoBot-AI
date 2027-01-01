---
type: fix
scope: backend
issue: 24544
breaking: false
---
`POST /orchestrator/workflow/plan` and the list of active workflows answer again; both failed on a field the plan does not have. The preview applies a requested strategy by the rule a run uses. A requested strategy is no longer reported as followed where it would run a task too early, and where the planner's own choice would too, the tasks run in sequence. When a planned sequence without declared dependencies is replaced, `strategy_request.gives_up` says so. The list shows your own workflows; an administrator sees all, and a finished one leaves it. A previewed plan is dropped once shown, so nothing can run it later.
