---
type: fix
scope: backend
issue: 16192
---
A replay that times out is now reported as unmeasured instead of as a regression. A gated eval run with one still fails, with exit code 2.
