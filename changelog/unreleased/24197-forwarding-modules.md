---
type: refactor
scope: backend, slm
issue: 24197
---
Many imports in product code and tests now name the module where the code lives instead of a forwarding file. Eight backend forwarding files that nothing uses any more were removed.
