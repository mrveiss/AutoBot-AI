---
type: fix
scope: voice
issue: 13299
---
A sentence that fails to synthesise on the voice connection, or comes back with no audio, is no longer dropped in silence: when none of it was heard, the page asks for it once more over HTTP, after the sentences already on the connection, and says so if speech is not available. A sentence that breaks off part way is reported. The error sent to the page is a fixed code and message, without the server's error text.
