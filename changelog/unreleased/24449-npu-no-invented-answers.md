---
type: fix
scope: npu
issue: 24449
---
The container NPU worker no longer answers with a text it made up. A model without a file, or on a worker without OpenVINO, fails to load with the reason and is not listed as loaded. The worker turns no model output into text, so it lists no task and answers every inference request with an error; the main host sends it none and does not probe it.
