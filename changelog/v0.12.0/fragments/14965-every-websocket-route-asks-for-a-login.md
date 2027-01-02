---
type: security
scope: backend
issue: 14965
---
Every live connection to the backend now refuses a caller without a login, and a test opens each of them to check it.
The start-up status is the one exception: it stays readable, so that the page can show it before anyone has logged in.
