---
type: fix
scope: code-intelligence
issue: 23164
---
The code-intelligence analyze, health-score, security, performance, Redis, security-score and report routes now analyse a registered source named by `source_id`, and the response names it. They no longer accept a filesystem path: a request without `source_id` answers 422 (inline-code analysis on `POST /analyze` is unchanged), and an unknown source answers 404. The analytics panels send the selected source and request nothing when none is selected. The live security score refresh works again, and the security, performance and Redis finding lists show their results with line numbers.
