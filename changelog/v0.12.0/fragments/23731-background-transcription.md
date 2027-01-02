---
type: feat
scope: backend
issue: 23731
---
A long recording is transcribed by the background run. Where the transcriber store is open, the voice, multimodal and knowledge audio routes answer 202 with a `recording_id` for one, and the transcriber routes follow it and give its transcript. If the recording is saved but its run cannot be queued, the answer is 503 with `queue_unavailable` and the `recording_id`: the recording is kept, so run it again from the transcriber rather than uploading it again. Without the store, and for a knowledge link when the task queue cannot be reached, the route does the work in the request as before. A recording handed over this way goes to no external speech provider.

`AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS` is replaced by `AUTOBOT_WHISPER_LOAD_STALL_SECONDS`, and the meaning changed: it was the longest a whole model load could take, and it is now the longest a load may go without download progress. Setting the old name only logs a warning at startup.

The download of a handed-over link and the decoding of long media go to `AUTOBOT_MEDIA_WORK_DIR`, by default `media-work` under the data directory; if that default cannot be created, the system temporary directory is used and a warning says so. A knowledge link handled in the request still downloads into the system temporary directory. The compose files give the backend and the worker each a volume for the work directory.

Only an administrator may name a collection when adding a transcript to the knowledge base; anyone else gets 403. Adding without a collection works as before.
