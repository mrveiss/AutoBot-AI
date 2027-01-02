---
type: fix
scope: codebase-analytics
issue: 17629
---
Environment analysis works again: its analyzer failed to load on every request and the screen showed an empty result. When the analyzer cannot be made, or an analysis fails or times out, the screen now states why. Code ownership analysis no longer fails on a timezone comparison.
