---
type: fix
scope: voice
issue: 23708
---
An administrator's switch of the realtime voice provider now applies to every backend worker and survives a restart. A voice session is refused when the chosen provider is not the one the screen named, or when the saved choice cannot be read.
