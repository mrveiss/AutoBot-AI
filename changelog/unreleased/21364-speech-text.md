---
type: feat
scope: voice
issue: 21364
---
A text is now prepared for speaking by the server, the same way on every speech route and on the voice connection: code blocks are left out, markdown is removed, and a URL or a file path is said as a few words in the request's language (a language without those words keeps them as written). A text with nothing to say is answered with a short silence, without asking the speech engine.
