---
type: feat
scope: shared
issue: 15941
---
New rows in many LLC tables (projects, sprints, goals, contacts, roles, budgets, secrets, API keys and others) now get time-ordered UUIDv7 ids from one helper, `autobot_shared.ids.time_ordered_id`. Existing ids are unchanged.
