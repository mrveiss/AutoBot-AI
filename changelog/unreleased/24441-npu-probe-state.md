---
type: fix
scope: npu
issue: 24441
---
A worker the probe marked degraded or offline now stays so while its health check only answers, and the probe goes on asking it: a passed probe, or a request answered without an error, brings it back, and an unreachable worker shows that instead. The run of failures is shared by all backend processes and kept over a restart; it lapses a few probe intervals after the probe stops. The admin console shows the message of a worker's state in the list of workers, and a degraded worker is coloured as a warning.
