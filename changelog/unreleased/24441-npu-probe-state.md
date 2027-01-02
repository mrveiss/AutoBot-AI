---
type: fix
scope: npu
issue: 24441
---
A worker the probe marked degraded or offline now stays so while its health check only answers, and the probe goes on asking it: a passed probe, or a request answered without an error, brings it back, and an unreachable worker shows that instead. One backend process probes each worker, the run of failures is shared by all and kept over a restart, and it lapses a few probe intervals after the last probe that judged the worker. The admin console shows the message of a worker's state in the list of workers, and a degraded worker is coloured as a warning.
A worker that answers correctly is no longer marked for being slower than the others; that is logged. The probe leaves a worker with work queued alone while it finishes model calls, and asks it again when it finishes none.
