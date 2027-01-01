---
type: fix
scope: slm
issue: 24112
---
The SLO and alert rule pages of the SLM list what is stored; they were always empty. An SLO on throughput is judged by the requests per minute, and an SLO takes only a metric and a unit that can be judged.
