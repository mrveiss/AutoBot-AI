---
type: feat
scope: voice
issue: 23107
---
A voice note sent over Telegram or WhatsApp is now transcribed by the speech recognition chosen on the SLM admin panel, and the agent receives the words, marked as a voice note; with an external provider chosen, the audio is sent to it. A note that cannot be read is said so to the sender and the agent, with the reason in general terms. `AUTOBOT_CHANNEL_VOICE_NOTE_MAX_SECONDS` (600) limits a note's length and `AUTOBOT_AUDIO_UPLOAD_MAX_BYTES` its size. Transcription runs behind the webhook request, and a chat's messages are answered in order; `AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX` (4) bounds how many notes are transcribed at once. WhatsApp images, videos and documents are now downloaded only up to `AUTOBOT_CHANNEL_MEDIA_MAX_BYTES` (100 MiB), and a Telegram video note is no longer dropped.
