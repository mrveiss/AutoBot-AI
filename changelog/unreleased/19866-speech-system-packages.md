---
type: fix
scope: install
issue: 19866
---
The backend Docker image now installs `espeak-ng`, from the same list of speech packages the ansible backend role installs. When the speech service cannot be reached, its address serves no speech routes, or a stream holds no audio, speaking, synthesizing, one-off cloning and creating a voice answer "not available" (503) instead of a server error or a cut stream. A request for a voice the service does not have answers 404 `voice.not_found`. The voice WebSocket, the voice list and voice deletion are unchanged.
