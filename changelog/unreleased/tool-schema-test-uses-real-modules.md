---
type: chore
scope: tests
issue: 13224
---
The tool schema retry tests import the real tool handler instead of replacing it for the whole test session, and a new guard stops new module attribute writes of that kind.
