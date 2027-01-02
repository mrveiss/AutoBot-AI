---
type: security
scope: backend
issue: 17012
---
Changing the start-up phase through the API now needs an administrator. Reading the start-up status stays open, so
the page can show it before anyone has logged in.
