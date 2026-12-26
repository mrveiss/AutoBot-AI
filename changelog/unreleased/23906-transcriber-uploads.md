---
type: fix
scope: transcriber
issue: 23906
---
An upload whose browser goes away while its project is deleted leaves no audio file behind, and one that was already saved is still transcribed. Audio files that earlier project deletes left on disk are listed in an approval request; they are removed only when a person approves it, and each file is checked again first. The record of a failed relocation of the transcriber's data is completed after a restart.
