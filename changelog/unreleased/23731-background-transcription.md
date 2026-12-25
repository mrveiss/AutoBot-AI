---
type: feat
scope: backend
issue: 23731
---
A long recording is transcribed by the background run. Where the transcriber store is open, the voice, multimodal and knowledge audio routes answer 202 with a `recording_id` for one, and the transcriber routes follow it and give its transcript. Without the store, and for a knowledge link when the task queue cannot be reached, the route does the work in the request as before. A recording handed over this way goes to no external speech provider.

`AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS` is replaced by `AUTOBOT_WHISPER_LOAD_STALL_SECONDS`, and the meaning changed: it was the longest a whole model load could take, and it is now the longest a load may go without download progress. Setting the old name only logs a warning at startup.

Downloads and decoding go to `AUTOBOT_MEDIA_WORK_DIR`, by default `media-work` under the data directory, no longer the system temporary directory; the compose files give the backend and the worker each a volume for it.
