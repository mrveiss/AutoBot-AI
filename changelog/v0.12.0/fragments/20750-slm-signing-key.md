---
type: fix
scope: slm
issue: 20750
---

The SLM now signs its requests to the backend's internal routes. The backend has always refused unsigned ones, so approval proposals, claims and outcomes from the SLM and from updates never arrived. The installer and the built-in updater create one signing key where neither the SLM nor Redis has one, renew it on each update, and never replace an existing key: a missing or different copy is reported in the update summary. An installation whose service keys were rotated earlier can hold a key for the SLM in Redis only; the summary names that case, and changing it needs a person's approval. The backend's log now says only whether a refused request carried a signature.
