---
type: fix
scope: backend
issue: 23498
---
Transcriber recordings transcribe again. Before this fix, the speech providers were registered only by the backend's startup. The Celery worker, which runs every transcription, never registered them, so each recording reached language detection and then failed with "No speech provider available for language: auto". The transcriber's worker entry point now registers them through the same shared, idempotent path before its first recording, and the backend still registers each provider only once.
