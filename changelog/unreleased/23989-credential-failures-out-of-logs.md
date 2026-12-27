---
type: security
scope: secrets
issue: 23989
---
When something fails while a password, a token, a key or a certificate is handled, the log now names the kind of error and the place in the code. It no longer repeats the error's own text, which could quote the value. A check in the test suite covers these files from now on.
