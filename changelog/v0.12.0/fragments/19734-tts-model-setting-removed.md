---
type: fix
scope: slm
issue: 19734
---
The speech worker's `TTS_MODEL_ID` setting is removed: the engine loads only its own model, so the setting had no effect. The worker's health answer and startup log name the model that was loaded, and no longer report a problem about a model that never loads.
