---
type: refactor
scope: ci
issue: 21050
---
The API types of both web apps are generated from a schema that only the dump script shapes; the copies of that step in CI and in the commit hook are gone.
