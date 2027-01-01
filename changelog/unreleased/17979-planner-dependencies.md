---
type: fix
scope: backend
issue: 17979
breaking: false
---
The planner's task dependencies now reach the plan: the model gives each task an id, and the references are mapped to the plan's own task ids. A plan with dependencies now runs in that order, chat workflow steps included, instead of carrying references that matched nothing. Where a reference cannot be understood, the tasks run one at a time in the order listed. The preview and the answer of a run say when this happened, and a chat workflow says which step was not run because a step it needs did not complete.
