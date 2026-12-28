---
type: fix
scope: tests
issue: 23907
---
Every test starts with an empty log flood guard, so a test that asserts on a logged warning no longer fails because earlier tests logged the same line. Logging outside the tests is unchanged.
