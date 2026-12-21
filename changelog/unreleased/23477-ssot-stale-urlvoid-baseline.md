---
type: fix
scope: ci
issue: 23477
---
SSOT Coverage passes on main again. The baseline entry for the urlvoid literal that #23062 removed from threat_intelligence.py is pruned, so `--audit-baseline` no longer reports it as STALE.
