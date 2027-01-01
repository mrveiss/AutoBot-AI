---
type: feat
scope: frontend
issue: 24553
breaking: false
---
A plan waiting for approval now says when a step needs a task that is not part of the plan, and when the planner's dependencies were not understood. A step's own approval, also in the approvals inbox, shows the same warnings; a dependency that was not understood is named by step number or task name in your language, and a long list is cut with the number left out. The notice for a step skipped because a step before it did not complete is shown in your language.
