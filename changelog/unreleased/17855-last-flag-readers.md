---
type: refactor
scope: backend
issue: 17855
---
The last three inline flag readers use the shared one, so true, yes and on now switch on run-JWT enforcement and Redis fail-open, and off stops robots.txt checks. The uncalled with_rate_limit_retry decorator is removed; RateLimitHandler.execute_with_retry does that job.
