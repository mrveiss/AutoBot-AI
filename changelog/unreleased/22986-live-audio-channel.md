---
type: feat
scope: voice
issue: 22986
---
The server takes live microphone audio on a channel of its own: it finds where each sentence ends and has it recognised
by the speech recognition you configured, on this server or by your chosen provider, never both. With recognition on this server it also sends a first guess while you speak. Nothing said is written
to a log, and no audio is kept. Hands-free and full-duplex conversations use it; they show
"connecting" until you can be heard, and where the channel cannot be used each sentence is recorded and uploaded to the
same recognition.
