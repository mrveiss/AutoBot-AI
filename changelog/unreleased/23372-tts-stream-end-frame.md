---
type: fixed
scope: voice
issue: 23372
---
A spoken reply whose speech synthesis failed partway no longer plays as silence with no error. The backend now asks the speech worker to end each audio stream with an end frame, or with an error frame that carries a code, such as a voice deleted mid-reply or a synthesis failure, and reports a stream that stops without one as an error. A worker that predates the end frame is still read the old way, and a backend that does not ask still gets the old stream, so the worker and backend can be updated in either order.
