---
type: refactor
scope: slm-frontend
issue: 22161
---
The admin console's monitoring and performance pages take their limits, refresh times, query windows, page sizes and fallback error texts from one place each, so the same figure has the same colour on every screen. Node cards and NPU pages now turn amber at 70% and red at 90%, like the other pages.
