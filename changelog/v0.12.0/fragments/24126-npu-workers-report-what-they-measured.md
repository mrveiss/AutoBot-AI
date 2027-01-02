---
type: fix
scope: npu
issue: 24126
---
The NPU pages of the server manager show what a worker measured. The worker is asked on its own port, a figure it did not measure reads "Not reported" instead of 0, averages count only the workers that reported the figure, and a detected worker is shown as detected. The workers no longer make up utilization, temperature and power, and they count and time their requests.
