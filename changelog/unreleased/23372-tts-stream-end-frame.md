---
type: fixed
scope: voice
issue: 23372
---
A spoken reply whose speech synthesis failed partway no longer plays as silence with no error. The speech worker now ends every audio stream with an end frame, or with an error frame that carries a code, such as a voice deleted mid-reply or a synthesis failure. The backend reports a stream that stops without one as an error. A worker that predates the end frame is still read the old way, so the worker and backend can be updated in either order.
