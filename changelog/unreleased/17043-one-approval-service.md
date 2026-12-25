---
type: refactor
scope: backend
issue: 17043
---
Platform and Company OS approvals now create and change their rows through one approval service, with the company as an optional scope. Each status change now leaves a system note in the approval history, and a scoped approval is announced only to its company. An expired company approval can no longer be decided or counted as pending, and a new guard fails on any code that deletes or rewrites an approval row outside that service.
