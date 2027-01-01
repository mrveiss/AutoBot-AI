---
type: fix
scope: npu
issue: 24342
---
Semantic search on the NPU worker ranks the documents the backend sends, with the embedding model; it answered with an error before. The worker's health check probe asks a loaded model in a request the worker accepts, and a worker it could not probe says so, with the reason, in its status. The worker has `GET /models` and `POST /models/load` (main host only), and a batch of embeddings is no longer refused as an unknown task.
