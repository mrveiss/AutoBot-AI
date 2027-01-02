---
type: fix
scope: analytics
issue: 24382
---
The cost, agent, behavior and export analytics routes answer on one address each, the one the screens use (`/api/analytics/cost/...` and so on). The doubled forms (`/api/analytics/cost/cost/...`, `/api/analytics/agents/agents/...`, `/api/analytics/behavior/behavior/...`, `/api/analytics/export/export/...`) are gone.
