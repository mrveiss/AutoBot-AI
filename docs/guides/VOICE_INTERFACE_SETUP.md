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

Speech recognition uses what an administrator chose, and nothing else: an external provider, AutoBot's own servers, or
nothing. A new install is not configured, and then recognition is answered with "Speech recognition is not configured".
A stored key is not a choice.

An administrator chooses on the SLM, under **Settings, Admin, Speech recognition** (`PUT
/api/voice/speech-setup/choice`, accepted only from that page of a signed-in administrator): Deepgram, AssemblyAI, Google Cloud, Tilde (Latvian), this server, or nothing. The
choice holds for every way speech is recognised: the transcriber and recordings handed to it, `POST
/api/voice/transcribe`, knowledge-base audio, multimodal voice input and the server microphone. Nothing switches between
a provider and this server by itself:

- A provider that fails, or does not take the language, gives an error. In a transcript that is read turn by turn,
  the turn is marked as not recognised, with the reason; the recording is kept and can be run again.
- A file or clip whose language nobody named and that cannot be identified goes without one to Deepgram or
  AssemblyAI, which detect it. Other providers get it under `voice_interface.stt_language`, and refuse it when that
  is not set; the interface language is not used. In a transcript read turn by turn, a turn whose language cannot be decided is
  still not sent.
- Google (Cloud and web) takes about a minute in one request, and Tilde publishes no limit: a longer file goes to
  them in pieces of at most a minute, the transcriber's recordings included. The pieces keep their own times; speakers
  are separated on AutoBot's servers, when separation is on, since a provider's speaker names do not carry between
  pieces.
- With an external provider, the local Whisper model is used only to name a language, and only when it is already
  complete on the host: it is never downloaded for that. Without it the provider detects the language, or gets
  `voice_interface.stt_language`; a transcriber recording then goes to the provider whole, not turn by turn. A
  configured default language of the transcriber is not sent as if someone had named it.

The choice is saved in `config/speech_recognition.json` of the backend and survives a restart; with Docker Compose it
is on the `backend_config` volume, which the worker reads too. The general settings routes do not write it. A choice
written earlier as `transcriber.asr_provider` in the settings files is taken over at the first start, which says so in
the log; afterwards that key is not read. This happens once per installation: if the choice file goes missing later,
recognition reads as not configured until it is chosen again. `TRANSCRIBER_ASR_PROVIDER` is only the default until a choice is
saved; it also accepts `generic` (the engine that can use Google's free web recognition). A provider key stored or
changed later takes effect without a restart.

Realtime voice (speech to speech) is separate: it has its own provider setting and does not follow this selection
(#23703).

## Speech models for single languages

The speech model used on AutoBot's own servers (`openai/whisper-base`, Apache-2.0, about 0.3 GB) is not fetched by
install, update, container start or a load. Where this server is chosen and the model is missing, AutoBot says so and
an administrator downloads it on the page above. A model already on the host stays and keeps working, also after an
update; after a change of its pinned revision it has to be downloaded again. For a host without internet: on a
connected host run
`HF_HOME=<empty folder> python -m autobot_shared.model_prefetch --speech`, then copy that folder's content into the
backend's `HF_HOME` (with Docker Compose, the model cache volume) and check there with
`python -m autobot_shared.model_prefetch --speech --check`.

A language can have a speech model of its own (`autobot_shared/ssot_hf_models.py`, `LANGUAGE_SPEECH_MODELS`). Today
that is Latvian: `AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19` (Apache-2.0, about 3.2 GB to download). No install,
update or service start fetches it.

An administrator downloads it on the SLM, under **Settings, Admin, Speech recognition**. The page shows size, licence and
free disk space first. A download shows its progress, goes on when the page is left, can be stopped and continues where it
was, and each file is checked against its pinned size and sha256 before it is used, and again at load.
Download, stop and remove are for a signed-in administrator on that SLM page. Each is in the audit log. Removal asks
for confirmation and is refused while the model downloads or is in use; the default model also while it is loaded,
which is until the backend restarts. On a
bare-metal install, run `install-bare-metal.sh` again and then `systemctl restart autobot-backend`, so that the
backend may write its model cache; until then the page says the cache cannot be written.

Without the page, fetch it on the backend host, as the service user and with the backend's `HF_HOME`:

```bash
python -m autobot_shared.model_prefetch --language lv
```

It is then used when there is enough free memory (`AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB` overrides the estimate):

| Speech | With a graphics card | Without one |
| --- | --- | --- |
| Recordings | the language's model | the language's model |
| Live speech | the language's model | the usual model, unless `AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU` is on |

It is off by default for live speech without a card because one lock serves every transcription and the latency there
has not been measured. A loaded model stays in the backend's memory (#20097). It is loaded only from the local model
cache, with no request to the model hub; a partly downloaded model counts as not installed.

While the model is loading, a live utterance waits for it for at most
`AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS` (30), counted from the start of the load, then the usual
model transcribes that utterance. It does not fall
back at once because for such a language the usual model is close to useless, so a short wait gives a better answer.
The load goes on in one thread of its own, waiting utterances hold no worker thread, and a later utterance uses the
model once it is there. Recordings wait for the load.

When another model transcribes instead, a recording shows a notice and the backend log says why, once per reason. The
response of `POST /api/voice/transcribe` has no field for it. Live speech reaches the model through that route:
hands-free, walkie-talkie, full-duplex and dictation in the chat box.

### The browser's own recognition

A browser may have speech recognition of its own, which can send the recording to the browser maker's servers. AutoBot
does not use it unless the user turns on **Use the browser's speech recognition** in the voice settings (off by
default, kept per person and browser). It then serves walkie-talkie, full-duplex and dictation; hands-free always uses AutoBot's.
If the browser's recognition has no network, AutoBot's own takes over; the other way round never happens.

AutoBot's own recognition records through the browser's microphone access, which needs a trusted HTTPS certificate.
Hands-free mode can answer only after the wake word (a switch in the voice settings, off by default; the words are set
on the SLM's speech page). Build settings of the frontend: `VITE_VOICE_WAKE_COMMAND_MS` (10000, how long the message may
follow the wake word said alone, or a tap that interrupted a reply) and `VITE_VOICE_WAKE_FOLLOWUP_MS` (8000, how long
after a reply the person may answer without it).

One recording is ended after `VITE_VOICE_MAX_UTTERANCE_MS` (300000, five minutes), a build setting of the frontend.

In hands-free and full-duplex the page sends the microphone to AutoBot as it is heard, and the server finds where each
utterance ends. Where that live channel cannot be used, the page records each utterance and uploads it to the same
configured recognition, and says so once. Build settings of the frontend: `VITE_VOICE_PCM_FRAME_MS` (100, the audio in
one message), `VITE_VOICE_AUDIO_READY_TIMEOUT_MS` (15000), `VITE_VOICE_AUDIO_PING_MS` (20000),
`VITE_VOICE_AUDIO_RETRIES` (3, before the page records instead), `VITE_VOICE_AUDIO_RETRY_MS` (500, doubled at each
retry), `VITE_VOICE_AUDIO_SLOT_RETRY_MS` (10000, between retries while the server still counts a dropped connection),
`VITE_VOICE_AUDIO_SLOT_WAIT_MS` (70000, how long those retries go on before the page records instead),
`VITE_VOICE_MIC_SILENT_MS` (5000, after which a microphone that gives no audio, or stays muted, is taken for gone) and
`VITE_VOICE_TURN_CUT_MAX_MS` (120000, the longest a cut utterance waits for the rest of it).

In hands-free and full-duplex, a sentence that stops on a word such as "to" or "and" is not sent at once: it waits for
the rest. The words are sent as they are `VITE_VOICE_TURN_HOLD_MS` (4000) after the last of them, and never later than
`VITE_VOICE_TURN_HOLD_MAX_MS` (15000) after they were first held. Both are build settings of the frontend. Only
languages with a word list (`src/utils/turnEndWords.json`, at present English) hold anything.

In full-duplex, what the microphone picks up over a reply interrupts it only once it is transcribed into words. A
transcript is taken for the reply heard back, and ignored, when it has four words or more and at least 80% of them
stand together in what was just spoken. Shorter ones always interrupt, so "stop" works even when the reply says it;
the other side of that is that an echo of one to three words can interrupt.

## One language per voice turn

In a voice conversation each turn has one language. The transcript, the reply and its speech use it, and it is stored
with your message (#20113). Typed chat, dictation into the message box and read-aloud are not affected.

- With AutoBot's own recognition the language is identified from the audio on this server, with the speech model
  that is already installed. Nothing is downloaded for it, and no audio is sent anywhere for it.
- It is taken when the recording is at least `AUTOBOT_VOICE_TURN_LANGUAGE_MIN_SECONDS` long (1.5) and the
  probability is at least `AUTOBOT_VOICE_TURN_LANGUAGE_MIN_CONFIDENCE` (0.5). Neither value has been measured.
- Otherwise the turn keeps the language of the chat's last voice turn; in a new chat it takes
  `voice_interface.stt_language`, else the interface language. A line by the transcript says so when what was heard
  differs, or on a first turn. A switch of language in a very short turn can therefore be written in the previous
  one: say it again in a longer sentence.
- Where no model here can identify a language (none installed, or an English-only one), recognition runs as it
  does otherwise, and the reply follows the value above.
- The browser's own recognition cannot detect a language. It listens in the chat's last one, else the interface
  language; switching needs AutoBot's own recognition, or a change of the language preference.
- An external provider is told a language only as named by you or decided by the audio. A kept or interface
  language is a hint: a provider that detects gets none, another gets it only when it takes it. A decided language
  the provider does not take is not sent, so the words are still transcribed.
- The speech worker speaks English. A voice turn in another language is answered in text, with a notice.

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
  vosk_model_path: ""        # empty: AUTOBOT_VOSK_MODEL_PATH
  preferred_tts: "pyttsx3"   # "gtts" allows the reserve Google voice
```

Vosk and Sphinx are providers in the registry when this host has their packages (and, for Vosk, its model). They come
after Whisper. `preferred_stt: vosk` puts Vosk ahead of Whisper for `stt_language`. The registry reads these settings at
start.

`preferred_tts: coqui` or `gtts` puts that engine ahead of the usual playback in `speak_with_fallback`; without it, that
method speaks as `speak_text` does.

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
