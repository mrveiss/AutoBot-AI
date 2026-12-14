---
type: fix
scope: voice
issue: 18477
---
The TTS worker's 422 for undecodable reference audio now carries the stable code `voice.unsupported_audio`. The backend maps a worker 422 to "unsupported audio" when it carries that code, or no code at all (a worker still on the older template keeps that mapping), and treats a 422 with any other code, or a request-validation 422, as a different error. The voice-constants single-home guard now also follows a walrus in a lambda or def default, a decorator, an annotation, or a class base.
