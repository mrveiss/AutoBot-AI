---
type: security
scope: secrets
issue: 23989
---
When something fails while a password, a token, a key or a certificate is handled, the log now names the kind of error and the place in the code. It no longer repeats the error's own text, which could quote the value. That includes failed requests to Telegram, Trello and webhooks, whose addresses contain a token or a key: the log now names a webhook by its host only. A check in the test suite covers these places from now on.
