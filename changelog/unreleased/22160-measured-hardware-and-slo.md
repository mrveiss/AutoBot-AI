---
type: fix
scope: monitoring
issue: 22160
---
Monitoring no longer shows invented values. The install metrics name the GPU and NPU that the server really finds, or say that there is none or that it could not be found out, and the overview says the same. The SLO compliance on the Performance pages is counted from the recorded traces, and reads "No data" without any.
