---
type: refactor
scope: backend,slm
issue: 24526
---
Hardware metrics, node credentials, classification helpers, role attachments, summarizers, provider adapters and media pipelines each have one home. The hardware monitor now reads and stores metrics off the event loop, and a summary with no text is no longer stored.
