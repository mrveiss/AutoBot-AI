---
type: fix
scope: backend
issue: 23409
---
The Deepgram, AssemblyAI, Google Cloud Speech and Tilde speech-to-text providers now read their credentials only from the System vault (the secrets page), on every use, so a rotation takes effect without a restart. They no longer read `DEEPGRAM_API_KEY`, `ASSEMBLYAI_API_KEY`, `GOOGLE_APPLICATION_CREDENTIALS` or `TILDE_API_KEY` from the environment. A key that is set only in the environment can be moved into the vault with the provider-key migration action.

Deploy-time change for Google Cloud Speech: it no longer uses a key-file path. Store the service-account JSON itself on the secrets page under `GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON`; no key file is needed on disk. `GOOGLE_APPLICATION_CREDENTIALS` is no longer read by speech and is not offered for migration. A cloud provider is still registered only when its key is in the vault at startup, so a key added later needs a restart to register.
