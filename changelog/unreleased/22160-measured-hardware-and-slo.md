---
type: fix
scope: monitoring
issue: 22160
---
Monitoring no longer shows invented values. The install metrics name the GPU that the server really finds, say whether it can use an NPU, or say that this could not be found out, and the overview says the same. The SLO compliance on the Performance pages is counted from the recorded traces, and reads "No data" without any, as latency and error rate do. An NPU is found again with OpenVINO 2026.
