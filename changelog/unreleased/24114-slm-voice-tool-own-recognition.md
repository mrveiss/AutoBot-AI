---
type: fix
scope: frontend
issue: 24114
---
The admin console's Voice Interface tool now records an utterance and has AutoBot's own transcription recognise it. The browser's speech recognition, which may send the recording to the browser maker, is used only after the person chooses it in the tool; the choice is off by default and kept in that browser.
