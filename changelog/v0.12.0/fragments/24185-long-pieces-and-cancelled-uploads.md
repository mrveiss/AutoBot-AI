---
type: fix
scope: media
issue: 24185
---
No piece of a long recording is longer than `AUTOBOT_AUDIO_DECODE_MAX_SECONDS`, also when that is set below the piece length, and the time allowed per piece follows the length used. A transcriber upload whose request ends while its content is being checked is still stored and started when the content is accepted, and leaves nothing behind when it is not.
