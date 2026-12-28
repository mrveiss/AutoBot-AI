---
type: fix
scope: backend
issue: 23742
---
A thread that asks for a Redis client while another thread is still building the shared connection manager now gets a complete manager. Before, it could get a half-built one and fail with an `AttributeError`.
