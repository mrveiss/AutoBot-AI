---
type: fix
scope: npu
issue: 24280
---
The Windows NPU worker names the device the model manager selected. Its answers no longer say "NPU" for work done on a GPU or the processor. When the device is not known, or was only assumed because the `openvino` package is missing, `device` is null and the server manager shows it as unknown. A cached vector keeps the device that made it, and `optimized_for_npu` is true only for a model on the NPU. A semantic search says `mock` when the query's vector was made up, an empty OpenVINO device list counts as no list, and `/device-info` calls the default device `default_openvino_device`.
