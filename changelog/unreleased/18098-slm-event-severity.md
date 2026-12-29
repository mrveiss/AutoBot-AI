---
type: refactor
scope: slm
issue: 18098
---
SLM node events and security events now use the one shared `Severity` scale instead of two private copies. Stored values and API responses are unchanged.
