---
type: fix
scope: backend
issue: 22302
---
A recording that is silent in the part used to detect its language (the first 30 seconds) no longer gets a language from that silence. A language named in the file name still applies; otherwise the speech model detects the language itself.
