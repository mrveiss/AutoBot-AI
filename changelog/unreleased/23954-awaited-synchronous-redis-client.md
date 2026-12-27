---
type: fix
scope: backend
issue: 23954
---
WhatsApp settings can be saved and read again, and requests to the NPU worker are signed when a service key is stored at the time the backend opens its connection: both awaited the synchronous Redis client, which always failed. With Redis unavailable, saving WhatsApp settings fails with an error. A repository check refuses any new call that awaits the synchronous client.
