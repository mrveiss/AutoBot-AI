---
type: fix
scope: ci
issue: 17183
---
The hardcoded-value check no longer refuses a model name or URL cited in a Python docstring. The same text used as a value is still refused.
