---
type: refactor
scope: backend,slm
issue: 24526
---
Hardware metrics, node credentials, classification helpers, role attachments, summarizers, chunk extractors, provider adapters and media pipelines each have one home. The hardware monitor now reads and stores metrics off the event loop, a summary with no text is no longer stored, and an offline service no longer scores as healthy.
