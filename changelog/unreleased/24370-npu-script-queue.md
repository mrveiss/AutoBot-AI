---
type: fix
scope: npu
issue: 24370
---
The older NPU worker script no longer loses a task when it stops right after taking it, and no longer reports a completed task as failed. It needs Redis 6.2 or newer. A task that cannot be parsed is published as failed with its text. Tasks an earlier run left in the processing queue are reported at start and stay there.
