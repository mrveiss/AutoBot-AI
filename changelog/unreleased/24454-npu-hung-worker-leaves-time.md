---
type: fix
scope: npu
issue: 24454
---
A hung NPU worker no longer uses up a request's whole time: while another worker known to be healthy waits behind it, an attempt gets two thirds of the time left, and any other attempt, also a single worker's, gets all of it. A connection to a worker has a short limit of its own. Both are set by `AUTOBOT_NPU_ATTEMPT_SHARE` and `AUTOBOT_NPU_CONNECT_TIMEOUT_SECONDS`.
