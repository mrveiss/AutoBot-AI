---
type: fix
scope: backend
issue: 18905
---
The SDK response model check ignores pydantic's parametrised generics, so its result no longer depends on which tests ran first.
