---
type: fix
scope: codebase-analytics
issue: 20491
---
Codebase Analytics: the pages of one export share one read of the findings after any recorded end of an indexing run, completed or not.

Codebase Analytics: the statistics, problem charts, problems, code smells, declarations and hardcoded values sections say when the indexing run that made their rows completed. Rows of a run that has not completed carry no time.
