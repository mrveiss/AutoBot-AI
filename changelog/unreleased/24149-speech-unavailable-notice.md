---
type: fix
scope: voice
issue: 24149
---
A speech service that cannot be reached is now told apart from an installation without voices: the voice list answers 503 when the speech service cannot be asked, and the page says "Speech is not available right now." A single failed or aborted voice-list request still shows nothing.
