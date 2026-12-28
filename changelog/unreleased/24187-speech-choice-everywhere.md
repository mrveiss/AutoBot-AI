---
type: change
scope: voice
issue: 24187
---
The choice of speech recognition now holds for every way speech is recognised, including voice input, knowledge-base audio and recordings handed to the transcriber; when an external provider is chosen, that audio goes to it. A turn it cannot recognise is shown as not recognised, with the reason, and the recording can be run again. A provider key stored after startup works without a restart. `GET` and `PATCH /api/transcriber/providers` are removed; the choice is set on the SLM's speech page.
With an external speech provider chosen, audio whose language nobody named or could identify is sent without one to a provider that detects it (Deepgram, AssemblyAI), and otherwise under the language set in voice_interface.stt_language; without that setting it is refused. The interface language is not used. A file longer than Google or Tilde take in one call is sent in pieces, transcriber recordings included. The local model names a language for an external provider only when it is already on the host. The server microphone follows the same rule.
Changes to speech settings are accepted only from the SLM page of a signed-in administrator, with an account in the SLM's own user database. The audit log names that person. The SLM and AutoBot need the same signing secret, and clocks that differ by no more than a few seconds.
