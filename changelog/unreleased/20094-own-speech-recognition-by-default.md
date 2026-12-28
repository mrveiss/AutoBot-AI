---
type: fix
scope: frontend
issue: 20094
---
Voice input is recognised by AutoBot itself. Before, walkie-talkie, full-duplex and dictation in the chat box used the browser's speech recognition, which may send the recording to the browser maker's servers, without asking. It is now used only by those who turn on "Use the browser's speech recognition" in the voice settings. AutoBot's own recognition needs a trusted HTTPS certificate for the microphone, also in walkie-talkie mode; there and in dictation a second press ends the recording, and the words appear after it instead of while you speak.
