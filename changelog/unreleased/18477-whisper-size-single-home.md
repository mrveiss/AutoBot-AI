---
type: fix
scope: voice
issue: 18477
---
The audio connector's `whisper_model` is now stripped and lower-cased, so `"Base"` or `" base "` reaches the pinned pipeline. Unset or blank means the pinned size, which is derived once in `autobot_shared/ssot_hf_models.py` (`SPEECH_TO_TEXT_SIZE`); the chunked-upload schema, the audio pipeline config and the upload form route now use that instead of a literal `"base"`. A size outside openai-whisper's model names (`WHISPER_MODEL_SIZES`) is refused, because CPU Whisper would otherwise read the string as a checkpoint path. Voice command lookup is now case-normalised (#23113), and two docstrings are corrected (#16064, #17780).
