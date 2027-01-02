---
type: refactor
scope: chat
issue: 23387
---
The frame around a tool's result is imported from its one home, `autobot_shared.prompt_rules`, by
both callers; the second name for it is gone.
