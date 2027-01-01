---
type: fix
scope: slm
issue: 24548
---
After a rollback the SLM now records each updated node at the commit it was rolled back to, so the node reads as outdated instead of up to date. The update playbooks name the commit they deployed, and the SLM derives a node's status from it; a report without a commit no longer changes the recorded one.
