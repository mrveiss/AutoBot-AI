---
type: fix
scope: code-intelligence
issue: 23729
---
Reading the security score while a scan is queued or running does not queue another one, and a failed scan is reported. When the state of the scan cannot be read, the answer is 503 and no scan is queued.
