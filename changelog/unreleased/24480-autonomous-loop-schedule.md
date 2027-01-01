---
type: fix
scope: knowledge
issue: 24480
---
The autonomous knowledge loop's schedule now fires on every matching minute of every day and understands lists, ranges and steps, in UTC. An unreadable schedule is reported when it is loaded and the loop does not run on it.
