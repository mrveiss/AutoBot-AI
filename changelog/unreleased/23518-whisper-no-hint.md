---
type: fix
scope: backend
issue: 23518
---
A recording or voice clip transcribed with no language hint (an upload the language decision routes to auto-detect) no longer fails with "NoneType object is not iterable". Whisper is now always handed a dict of generation options, empty when there is nothing to set, as the speech-recognition pipeline requires.
