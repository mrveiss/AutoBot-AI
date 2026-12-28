---
type: fix
scope: company-os
issue: 14864
---
Agents that were just hired, added or imported can now be found by what they can do. Saving an agent no longer waits for the search index, and a failed index entry appears in the company's activity log.
Importing a template that contains agents into a company no longer fails on the production database while it looks for names already taken.
