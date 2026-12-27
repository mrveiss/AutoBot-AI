---
type: feat
scope: voice
issue: 20110
---
Latvian can be transcribed on the backend host by a Latvian speech model, for recordings and for speech sent to the server. Fetch it once with `python -m autobot_shared.model_prefetch --language lv` (about 3.2 GB); without it, or without the memory for it, speech is transcribed as before and the recording or the log says so. Vosk and Sphinx are speech providers when installed, the Generic provider can be chosen in the settings, and the multimodal audio result no longer carries a second transcript (`wav2vec_transcription`).
