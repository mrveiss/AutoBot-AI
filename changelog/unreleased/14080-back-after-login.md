---
type: fix
scope: frontend
issue: 14080
---
A person whose session ends now comes back, after signing in, to the page they were on, with its query and hash. The login page reads `?redirect=` and follows it only to a page of this app; the router still decides whether that page may be seen. Query and hash are left out when they name a token, code, key or password, and a shared-conversation link is never put into the login address.
