---
type: fix
scope: ci
issue: 23480
---
self-hosted-runner-health no longer fails on six zero-job runs that GitHub cannot cancel. They are listed, each with its issue, and reported as known uncancellable instead of failing the check. A listed run that is gone or no longer stuck fails the check, so the list can only shrink.
