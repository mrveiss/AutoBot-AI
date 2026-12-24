# Voice Interface Setup Guide

## Overview

Speech in AutoBot goes through shared owners; there is no separate voice stack to install.

| Job | Owner |
| --- | --- |
| Speech to text (files, uploads, live voice) | the speech provider registry, `voice_processing/providers/`, over the pipeline in `media/audio/pipeline.py` |
| Text to speech | the speech worker client, `services/tts_client.py` |
| Offline speech on the backend host | `services/offline_speech.py` (pyttsx3) |
| Reserve speech engines | `services/reserve_speech.py` |
| Backend host microphone and speakers | `voice_interface.VoiceInterface`, using `media/audio/microphone.py` and `media/audio/playback.py` |

All paths are under `autobot-backend/`.

## Optional packages for the backend host

The core voice routes work without these. Each one enables a single feature, and a missing one is reported as
"not available" with the package name.

| Package | Enables |
| --- | --- |
| `SpeechRecognition` and `PyAudio` | phrase-detected microphone capture |
| `sounddevice` | microphone capture without PyAudio, and playback |
| `soundfile` | playback |
| `pocketsphinx` | local Sphinx recognition |
| `vosk`, plus a model directory in `AUTOBOT_VOSK_MODEL_PATH` | Vosk recognition |
| `pyttsx3`, plus a system speech driver such as `espeak-ng` | offline speech |
| `TTS` | the reserve neural voice |
| `gtts` | the reserve Google voice, only when `preferred_tts: gtts` |

`PyAudio` needs the PortAudio headers (`portaudio19-dev` on Debian and Ubuntu). Decoding recordings for
knowledge ingest needs the `ffmpeg` binary.

## Where audio goes

Audio leaves the AutoBot host only when a cloud provider has been explicitly chosen. A stored cloud key is not a
choice, and nothing falls back to an external service on its own.

Known gap until #18233 is finished: a cloud provider whose key is stored is still tried before the local engine, even
when it is not the chosen one. Remove the key to keep audio on the host.

## API routes

- `POST /api/voice/transcribe` - speech to text for an uploaded clip
- `POST /api/voice/listen` - capture one phrase from the backend host's microphone and transcribe it
- `POST /api/voice/speak` and `POST /api/voice/synthesize` - text to speech
- `GET /api/voice/voices` - available voices

## Configuration

The `voice_interface` section of `config/config.yaml`, read by `VoiceInterface`:

```yaml
voice_interface:
  stt_language: "en"
  preferred_stt: ""          # "vosk": see the note below
  preferred_tts: "pyttsx3"   # "gtts" allows the reserve Google voice
```

`preferred_stt: vosk` tries the local Vosk model first, but only in the reserve method `listen_with_fallback`, which no
API route calls. `POST /api/voice/listen` always uses the provider registry.

`preferred_stt: google` no longer has an effect and logs a warning at start.

## Troubleshooting

- **No microphone detected**: check the system audio settings and permissions; `arecord -l` lists devices.
- **No offline speech**: install a speech driver (`sudo apt-get install espeak-ng`) and `pyttsx3`.
- **A feature says "not available"**: install the package named in the message, from the table above.

## Tuning how fast a reply starts speaking

The chat speaks a reply's opening chunk as soon as it reaches a clause boundary of at least
`OPENING_CLAUSE_MIN_CHARS` (16) characters, or a word boundary of at least
`OPENING_WORD_MIN_CHARS` (48) (`autobot-frontend/src/utils/ttsSentences.ts`, #13103). To hear
other values before changing them, render candidates through the real chunker and voice:

```bash
AUTOBOT_API_BASE=https://<your-host>/api AUTOBOT_TOKEN=<a logged-in user's bearer token> \
  node autobot-frontend/scripts/tts-listening-test.mjs [out-dir]
```

It writes one WAV per candidate, plus `LISTEN.md` (what to listen for) and `manifest.md` (every
chunk's text), to `out-dir`, by default `<os temp dir>/autobot-tts-listening-test`. `--dry` writes
only `manifest.md`, without calling the backend. It needs Node 22.18+ or 24.
