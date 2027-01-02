---
type: security
scope: security
issue: 14882
---
The two settings for how strictly a rule is applied, one for access control and one for security policies, can no longer be mixed up unnoticed. Comparing one with the other now raises an error. Before, the comparison was simply false, which reads as "do not enforce".
