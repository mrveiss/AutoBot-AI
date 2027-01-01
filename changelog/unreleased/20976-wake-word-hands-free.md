---
type: feat
scope: voice
issue: 20976
---
Hands-free mode has a new switch in the voice settings, off by default: "answer only after the wake word". When it is on, a sentence has to begin with the wake word: AutoBot uses what follows it and drops the text of everything else. The wake word alone makes the next utterance the message, and after a reply you can answer once without it for a short time. Every utterance still goes to AutoBot's speech recognition.
