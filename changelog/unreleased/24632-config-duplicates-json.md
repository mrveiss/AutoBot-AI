---
type: fix
scope: codebase-analytics
issue: 24632
---

The config duplicates list shows a repeated default that JSON cannot carry as its text, and a `...` default counts as required, not as a value.
