---
type: fix
scope: codebase-analytics
issue: 24471
---
A repository's credential is checked before it is stored on a code source. It has to be a token or an API key in the secrets store that the person saving may read there; otherwise saving is refused with one sentence. The credential lists of the source and repository dialogs offer these two kinds.
