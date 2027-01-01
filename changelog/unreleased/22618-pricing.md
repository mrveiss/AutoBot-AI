---
type: fix
scope: pricing
issue: 22618
---

A cache price that a pricing row or an admin override does not state is now unknown (null) instead of 0, which read as free.
