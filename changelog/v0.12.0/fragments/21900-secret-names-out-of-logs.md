---
type: security
scope: secrets
issue: 21900
---
The names of stored secrets, and error texts that could carry them, no longer reach the logs or the error messages of the secrets pages and services. A refused request on the server manager's Secrets page now answers a fixed code and text; the key is in the server manager's log. A check in the test suite keeps new code to the same rule.
