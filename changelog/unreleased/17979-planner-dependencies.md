---
type: fix
scope: backend
issue: 17979
breaking: false
---
The planner's task dependencies now reach the plan: the model gives each task an id, and the references are mapped to the plan's own task ids. A plan with dependencies now runs in that order, chat workflow steps included, instead of carrying references that matched nothing. Where a reference cannot be understood, the tasks run one at a time in the order listed.
