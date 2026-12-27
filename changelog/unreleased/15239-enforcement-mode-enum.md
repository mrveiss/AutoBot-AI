---
type: refactor
scope: security
issue: 15239
---
Session ownership checks compare the enforcement mode as `EnforcementMode` instead of as text. Behaviour and stored values are unchanged.
