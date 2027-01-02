---
type: chore
scope: guards
issue: 19353
---

The glob-declaration guard reads patterns built with f-strings and literal .format calls, and fails on one of those it cannot read. A small workflow runs the guards behind them when the files they read change and the python suite does not run.
