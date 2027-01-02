---
type: security
scope: voice
issue: 23316
---
Cloning a voice now needs the speaker's consent on record: confirm that it is your own voice, or name the speaker who agreed. A clone requested without that is refused. Who attested and when are stored with the voice. Voices created before this are listed as "consent not recorded" and are not removed. Every speech response AutoBot generates is now marked as synthetic, with an `X-Synthetic-Audio: ai-generated` header on the voice routes and the same marker on the voice WebSocket's speech-start event.
