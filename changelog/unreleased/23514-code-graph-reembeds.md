---
type: fix
scope: knowledge
issue: 23514
---
The code-graph indexer no longer embeds a function or class whose embedded text the graph already holds: after an update, an interrupted run or a changed file, only new or renamed units reach the embedding model, and they are sent in batches. A cache that survived an emptied collection is dropped and logged, and each run logs how many units it embedded and how many it kept. A directory run saves its hash cache every few files instead of after each one, an unchanged stored unit or call is not written again, and a changed embedding model re-embeds the source.
