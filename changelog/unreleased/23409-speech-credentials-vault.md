---
type: fix
scope: backend
issue: 23409
---
The Deepgram, AssemblyAI, Google Cloud Speech and Tilde speech-to-text providers now read their credentials only from the System vault (the secrets page), on every use. A rotation saved on the secrets page takes effect without a restart in the process that served the save; other processes, such as Celery transcription workers, keep the value they loaded until they restart; cross-process refresh is tracked in #22628. They no longer read `DEEPGRAM_API_KEY`, `ASSEMBLYAI_API_KEY`, `GOOGLE_APPLICATION_CREDENTIALS` or `TILDE_API_KEY` from the environment. A key that is set only in the environment can be moved into the vault with the provider-key migration action.

Deploy-time change for Google Cloud Speech: it no longer uses a key-file path. Store the service-account JSON itself on the secrets page under `GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON`; no key file is needed on disk. `GOOGLE_APPLICATION_CREDENTIALS` is no longer read by speech and is not offered for migration. Deepgram, AssemblyAI and Google Cloud Speech are still registered only when their key is in the vault at startup, so a key added later needs a restart to register them. Tilde is registered whether or not its key is present.
