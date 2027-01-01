---
type: fix
scope: backend
issue: 24409
---
The declaration analysis and the development speed-up analyses now match their built-in patterns as patterns, and a code index that could not be built is reported as a failure instead of an empty result. The code search type `regex` is no longer offered and answers 400, because a typed pattern cannot be given a time limit.
