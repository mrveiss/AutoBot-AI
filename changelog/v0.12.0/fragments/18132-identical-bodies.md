---
type: refactor
scope: backend
issue: 18132
---
Function bodies that were copied between backend files now have one definition each. Network scans now report a port as open only when its state is "open", and the validation dashboard counts a phase at 0 % as stalled.
