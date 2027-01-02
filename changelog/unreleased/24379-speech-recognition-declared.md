---
type: fix
scope: backend
issue: 24379
---
`SpeechRecognition` is now declared in the optional media requirements, and `flac` in the speech system packages, so an install made from the repository's files has the library the Generic speech provider needs. Nothing is selected by this: audio leaves the host only for a provider an administrator chose. `pocketsphinx` is left out, because it has no package for the Python AutoBot runs, so local Sphinx recognition still answers "not available", and now says why.
