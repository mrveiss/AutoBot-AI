---
type: fix
scope: backend
issue: 24150
---
`pyttsx3` is now declared in the optional media requirements, so an install made from the repository's files has the offline speech engine. A host without a speech driver installs and starts as before, and the engine answers "not available".
