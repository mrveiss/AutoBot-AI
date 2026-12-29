---
type: chore
scope: deps
issue: 18060
---
Install commands in workflows, scripts and Dockerfiles take the version of a shared package from `constraints/shared.txt`, and the check refuses one that states its own.
