---
type: perf
scope: ci
issue: 14115
---

The commit check that bans `print()` and `console.*` in production code now finds the files worth reading with one search, so a scan of the whole repository takes seconds instead of minutes. What it reports is unchanged.
