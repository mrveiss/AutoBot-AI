---
type: chore
scope: deps
issue: 18060
---
Install commands in workflows, scripts and Dockerfiles may no longer state their own version of a package in `constraints/shared.txt`; a check refuses it. The OpenTelemetry exporters move into that file with their siblings.
