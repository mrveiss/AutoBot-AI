---
type: fix
scope: frontend
issue: 23071
---
A request whose server sends headers and then stalls the body no longer hangs its caller forever. `get`, `post`, `put`, `patch`, `delete` and `call` in the shared API client now keep the request deadline armed until the body has been read, error bodies included. When it expires they reject with `RequestTimeoutError` and cancel the transport, and a `rawRequest` override (request timing, circuit breaker) sees the same typed timeout. `rawRequest` keeps its documented streaming contract: its deadline covers the headers, and the caller owns the body read.
