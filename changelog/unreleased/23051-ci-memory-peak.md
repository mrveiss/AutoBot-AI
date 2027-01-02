---
type: chore
scope: ci
issue: 23051
---
Every CI job that leases memory on the shared host now prints the most it really used next to what it leased, so lease sizes can follow measured figures.
