---
type: fix
scope: backend
issue: 24547
---
GPU and model benchmarks, migrating an operation by name and NPU pipeline runs now answer that they are not implemented instead of reporting invented results, and agent and LLM service health read `unknown` until something is really asked. The long-running test suite helper now runs the test files instead of passing or failing them at random.
A health answer of unknown now counts neither as a success nor as a failure of an agent.
