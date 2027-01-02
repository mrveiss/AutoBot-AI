---
type: fix
scope: voice
issue: 23316
---
The TTS worker now starts with the AI watermark switched on: the AudioSeal weights load with the message size their model cards state, `audioseal` is pinned to 0.2.2, and its `torch.compile` step is off, which delayed the first sentence after a start by tens of seconds. Applying the TTS worker settings, and provisioning the worker, now wait for its health route after a restart and fail with the end of the worker's error log when it does not come up. Applying the settings restarts the worker every time, and fails too when the worker answers without a speech model, when its settings file could not be rewritten, or when no chosen node carries the role. The SLM page shows that reason and says that the saved switch stays as it is.
