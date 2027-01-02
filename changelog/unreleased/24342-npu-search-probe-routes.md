---
type: fix
scope: npu
issue: 24342
---
Semantic search on the NPU worker ranks the documents the backend sends, with the embedding model; it answered with an error before. The worker has `GET /models` and `POST /models/load` (main host only), and a batch of embeddings is no longer refused as an unknown task. The worker manager's regular probe now reaches the workers and can mark one degraded or offline; before, it asked for a route neither worker answered as expected, and did nothing. A worker it cannot judge says "Not probed" and why in its status. A request during the worker's shutdown is answered with 503 and says so.
A batch of embeddings that a worker does not confirm as real fails and holds no vectors.
