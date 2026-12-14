---
type: fix
scope: voice
issue: 18477
---
The TTS worker's 422 for undecodable reference audio now carries the stable code `voice.unsupported_audio`. The backend maps a worker 422 to "unsupported audio" only when it carries that code, so a different worker 422, such as a form-validation error, is no longer reported to the user as bad audio. The voice-constants single-home guard now also follows a walrus in a lambda or def default, a decorator, an annotation, or a class base.
