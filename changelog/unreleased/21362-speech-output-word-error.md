---
type: feat
scope: voice
issue: 21362
---
`python -m eval.speech.tts_round_trip` measures whether speech output is understood: it renders a fixed set of English and Latvian sentences through the TTS worker, transcribes them on the host and reports the word error rate per voice and language. The worker's health answer now names its engine release and default voice. It is a diagnostic with no threshold.
