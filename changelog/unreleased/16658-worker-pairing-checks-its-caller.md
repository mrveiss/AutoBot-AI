---
type: security
scope: npu-worker
issue: 16658
---
The Windows NPU worker accepts `/pair`, `/unpair` and `/model/optimize` only from its main host. The backend signs the whole request with the worker's existing service key, and each signed request works once. Before this, anyone who could reach the worker could take it over.

**Before updating a worker:** update the main host first, then copy the current `npu-worker.env` to the worker's service-keys folder (see the worker's README). A worker without the key keeps running but refuses to be paired, and the pairing result says which file is missing. An older worker can still be paired, with a notice to update it. A worker that answers that it is already paired with another host is no longer registered as if pairing had worked.

A new guard fails when a backend route without a login check returns a credential (#16657).
