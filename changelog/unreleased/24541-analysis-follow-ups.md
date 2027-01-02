---
type: fix
scope: analytics
issue: 24541
---
Codebase Analytics: a source deleted while it is indexed leaves no index behind, and the note on an unfinished
run no longer claims the last complete result when other findings are shown. A run whose completion cannot be
recorded fails. Import results credit submodules, relative and local modules correctly, the loop search says
when longer loops were not looked for, and a large analysis reports progress while it adds up its results.
