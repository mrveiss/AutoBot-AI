---
type: feat
scope: voice
issue: 24405
---
One request may now speak at most `AUTOBOT_VOICE_MAX_TEXT_CHARS` characters (default 2000): the voice routes and the voice connection refuse a longer text with `voice.text_too_long` before any work. The page reads the limit from `GET /voice/limits`, says when it shortens a spoken reply, and reads longer texts aloud in parts.
