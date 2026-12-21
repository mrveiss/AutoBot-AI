---
type: fix
scope: frontend
issue: 23071
---
A request whose server sends headers and then stalls the body no longer hangs its caller forever. `get`, `post`, `put`, `patch`, `delete` and `call` in the shared API client now keep the request deadline armed until the body has been read, error bodies included, and reject with `RequestTimeoutError` when it expires. `rawRequest` keeps its documented streaming contract: its deadline covers the headers, and the caller owns the body read.
