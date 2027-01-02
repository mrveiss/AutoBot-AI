---
type: fix
scope: voice
issue: 18477
---
Reference audio that cannot be decoded now gets the coded 422 (`voice.unsupported_audio`) instead of a 500, on both voice-reference routes.

At the worker, `/voices/create` returned 500 for garbage bytes named `.wav`. The backend always names the reference `.wav`, and pocket_tts 3.3.0 (`pocket_tts/data/audio.py:audio_read`) opens a `.wav` with stdlib `wave`. The worker caught only soundfile's `LibsndfileError`.

The worker now decodes the reference with pocket_tts's own reader first (`_read_reference`). Only an error raised inside that call becomes the 422: `wave.Error`, `EOFError`, `ValueError` or `LibsndfileError`. Any other error stays a 500, including the same `EOFError` class from a model-side file, and a missing soundfile. `/tts/clone-voice` gets the same handling. No worker 500 detail (synthesize, cloning, create) carries the exception's text any more, because that text named the worker's temp file or its voices directory.

At the backend, `/api/voice/clone-voice` now converts the reference to WAV the way `/voices/create` does. `TTSClient.clone_voice` raises `TTSReferenceAudioRejected` on the worker's 422, and the route answers it with the coded 422. Before, a garbage upload reached the worker raw and came back as a 500.
