---
type: fix
scope: backend
issue: 24409
---
The declaration analysis and the development speed-up analyses now match their built-in patterns as patterns, and a code index that could not be built is reported as a failure instead of an empty result. The code search type `regex` is no longer offered and answers 400, because a typed pattern cannot be given a time limit.
Answers now say how many files were read, could not be read, failed to index or were left out for their size; duplicate findings are joined and bounded. A folder indexed before this change is indexed again by the next analysis or index run; until then a search of that source says that the code index has to be built again.
