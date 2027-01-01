---
type: feat
scope: voice
issue: 23136
---
Speech output takes a speaking rate, from 0.5 to 2.0 of the voice's own speed, with both providers. The speech worker changes the speed without changing the pitch (`TTS_RATE_MIN` and `TTS_RATE_MAX` narrow its range), and the backend says so in its log when a worker is too old to apply it. The speech worker has to be updated. No screen or route sets a rate yet.
