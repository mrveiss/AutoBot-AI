---
type: fix
scope: voice
issue: 18477
---
The TTS worker now answers reference audio that cannot be read as WAV with the coded 422 (`voice.unsupported_audio`). Previously it returned a 500. The backend always sends the reference as `ref.wav`, and pocket_tts reads a `.wav` with the stdlib `wave` module, which raises `wave.Error` (no RIFF header) or `EOFError` (too short). The worker's 422 branch caught only soundfile's `LibsndfileError`. One helper, `_reference_rejection`, now classifies all three. Neither the 422 nor the 500 detail carries the exception's text any more, because that text named the worker's temp-file path.
