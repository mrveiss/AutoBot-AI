---
type: feat
scope: voice
issue: 20110
---
Latvian can be transcribed on the backend host by a Latvian speech model, for recordings and for speech sent to the server; on a host without a graphics card, live speech uses it only when `AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU` is on. Fetch it once with `python -m autobot_shared.model_prefetch --language lv` (about 3.2 GB); without it, or without the memory for it, speech is transcribed as before and the recording or the log says so. The speech provider selector can go back to "only on this computer". Vosk and Sphinx are speech providers when installed, and the multimodal audio result no longer carries a second transcript (`wav2vec_transcription`).
