---
type: fix
scope: voice
issue: 24406
---
A spoken reply that produces no audio no longer leaves hands-free mode stuck on "speaking": when speech fails, is refused or is switched off before anything sounds, the conversation listens again. In full-duplex mode, a reply that cannot be sent over the voice connection is asked for once over HTTP, with a notice when that fails too.
