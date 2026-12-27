---
type: fix
scope: frontend
issue: 23996
---
A request no longer waits without end when the server starts an answer and then goes silent. It fails after the usual time limit, which now counts from the last data received, so a large download that is slow but steady isn't cut off.
