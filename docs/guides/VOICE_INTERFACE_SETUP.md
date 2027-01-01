# Voice Interface Setup Guide

## Overview

Speech in AutoBot goes through shared owners; there is no separate voice stack to install.

| Job | Owner |
| --- | --- |
| Speech to text (files, uploads, live voice) | the speech provider registry, `voice_processing/providers/`, over the pipeline in `media/audio/pipeline.py` |
| Text to speech | `services/speech_output.py`, through the chosen provider in `voice_processing/synthesis/` |
| Offline speech engine (a provider of its own; answers for no other, #23066) | `services/offline_speech.py` (pyttsx3) |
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

An administrator chooses on the SLM, under **Settings, Admin, Speech** (`PUT
/api/voice/speech-setup/choice`, accepted only from that page of a signed-in administrator): Deepgram, AssemblyAI, Google Cloud, Tilde (Latvian), an OpenAI-compatible speech server, this server, or nothing. The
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

### An OpenAI-compatible speech server

For a server that answers `POST <address>/v1/audio/transcriptions`. On the same SLM page an administrator gives its
address and model id (`PUT /api/voice/speech-setup/server`), and then chooses it; saving the address does not choose
it. The two values are saved in `config/speech_server.json` of the backend, for the whole installation, and no address
is built in. A server that wants a key has it stored on the secrets page as `OPENAI_COMPATIBLE_STT_API_KEY`.

- The server may be on the same host, on the same network or remote. Every request goes through the shared outbound
  client under the egress policy. While one such request is sent, and for it alone, an address that resolves only to
  loopback or private addresses counts as internal; link-local and cloud metadata addresses never do; any other
  address must pass the public-only check, and `AUTOBOT_DISABLE_EXTERNAL_APIS` refuses it.
- Plain `http` is for this host and private networks; any other address needs `https`. Redirects are not followed.
- The address is shown only to who may change it. A stored key is sent to whatever address is saved.
- The server is asked for `verbose_json`, whose segments keep their times. Where it refuses that (400 or 422) it is
  asked once more for `json`, which gives one segment for the whole file. An answer is read up to
  `AUTOBOT_STT_SERVER_ANSWER_MAX_BYTES`.
- One request takes at most `AUTOBOT_AUDIO_DECODE_MAX_SECONDS` of audio (a longer file is sent in pieces) and
  `AUTOBOT_AUDIO_UPLOAD_MAX_BYTES` of data.

Realtime voice (speech to speech) is separate: it has its own provider setting and does not follow this selection
(#23703).

## Who speaks

Speech output uses the provider an administrator chose on the same SLM page, under **Speech output** (`PUT
/api/voice/speech-setup/output-choice`), and no other (#23066). The speech worker and the offline engine keep the
text on AutoBot and speak English. The speech server gets the text, and speaks the languages saved for it:

| Choice | What speaks |
| --- | --- |
| Speech worker (`local`) | this installation's speech worker; voices and voice cloning |
| Offline engine (`offline`) | `espeak-ng` through `pyttsx3` on the backend host; one plain voice, no cloning |
| OpenAI-compatible speech server (`openai_compatible`) | the server an administrator names; no cloning |

The offline engine needs the `pyttsx3` package, an optional media requirement, and the `espeak-ng` system library.
Without them the page says so and nothing is spoken. It speaks one text at a time
per backend process. It is never chosen automatically. With it, creating, cloning and
deleting a voice are refused with `voice.provider_cannot`.

- **Where a speech worker was deployed, it is already the speech output**: the deployment writes
  `AUTOBOT_SPEECH_OUTPUT_PROVIDER=local` into the backend's environment, and empty where there is no worker. An
  environment written before this variable counts a set `AUTOBOT_TTS_WORKER_HOST` as `local` until the role has run.
  With Docker Compose, which deploys no speech worker, that is a worker you named there yourself.
- **Elsewhere nothing is chosen until an administrator chooses**: speech is refused with
  `voice.speech_not_configured`, and the page says so.
- A worker run by hand on the default address, with nothing set, counts as not chosen: choose it on the page, or set
  `AUTOBOT_SPEECH_OUTPUT_PROVIDER=local` and restart the backend.
- A choice saved on the page always wins over the environment.
- A provider that cannot speak gives an error. No other provider or engine answers for it.
- A voice turn in a language the chosen provider does not list is refused, and its text stays on screen. Typed chat
  and read-aloud are spoken as before.
- People choose a voice, not a provider.

The choice is saved in `config/speech_output.json` of the backend, beside the recognition choice, and survives a
restart.

### An OpenAI-compatible speech server for speech output

For a server that answers `POST <address>/v1/audio/speech` with WAV audio. On the same SLM page an administrator
gives its address, model id, voices, default voice and languages (`PUT /api/voice/speech-setup/output-server`), and
then chooses it; saving the server does not choose it. The values are saved in `config/speech_output_server.json` of
the backend, for the whole installation, and nothing is built in. It is set apart from the server that recognises
speech. A server that wants a key has it stored on the secrets page as `OPENAI_COMPATIBLE_TTS_API_KEY`.

- The text to be spoken is sent to that address, and only while the server is the chosen speech output. AutoBot does
  not know its price and does not record how many characters are sent.
- The address rules are those of the recognising server above: plain `http` for this host and private networks only,
  the egress policy and `AUTOBOT_DISABLE_EXTERNAL_APIS` for any other address, and no redirects.
- The request connects to the addresses that were checked; `https` still checks the certificate against the name.
- The address is shown only to who may change it. A stored key is sent to whatever address is saved.
- A server name with several addresses is tried at each in turn while none takes the connection;
  `AUTOBOT_TTS_SERVER_CONNECT_TIMEOUT_SECONDS` limits the wait for one.
- One request may take `AUTOBOT_TTS_SERVER_TIMEOUT_SECONDS`, and an answer is read up to
  `AUTOBOT_TTS_SERVER_ANSWER_MAX_BYTES`. The answer must be PCM WAV.
- A voice AutoBot asks for that the server does not list is spoken with its default voice.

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

An administrator downloads it on the SLM, under **Settings, Admin, Speech**. The page shows size, licence and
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
One recording is ended after `VITE_VOICE_MAX_UTTERANCE_MS` (300000, five minutes), a build setting of the frontend.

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
- A voice turn in a language the chosen speech provider does not speak is answered in text, with a notice. This
  server's speech worker speaks English.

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

`preferred_tts: coqui` or `gtts` makes `speak_with_fallback` use that engine and no other; without it, that method
speaks as `speak_text` does.

`preferred_stt: google` no longer has an effect and logs a warning at start.

## Troubleshooting

- **No microphone detected**: check the system audio settings and permissions; `arecord -l` lists devices.
- **Speech is not configured**: choose who speaks on the SLM speech page.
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
