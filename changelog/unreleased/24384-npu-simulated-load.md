---
type: fix
scope: npu
issue: 24384
---
A model the Windows NPU worker could not load for real, where simulated loads are allowed, now answers with the stand-in vector marked `mock`, where its first embedding failed before. Answers of a simulated model are not counted as inferences, and `/stats`, `/model/optimize` and the benchmark say which model or result is simulated.
