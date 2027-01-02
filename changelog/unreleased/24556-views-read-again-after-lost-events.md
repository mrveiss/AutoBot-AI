---
type: fix
scope: frontend
issue: 24556
breaking: false
---
When live events may have been lost (`resync`), the sprint and kanban boards, the company dashboard, the activity feed, the approvals badge, the open canvas, the provider fallback view and the waiting-CAPTCHA notice read their state again, one read at a time. Notices, the reasoning trace, fallback chips, agent abstention events and the tool approval prompt have nothing stored to read again.

The canvas now loads the server's document and saves changes back to it, and an updated cell shows its text once. The `canvas_cell` event carries `content` (the whole cell) and `owner` instead of `delta`.
