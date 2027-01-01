---
type: fix
scope: backend
issue: 13767
---
The speech throughput metrics now include speech made as one whole clip (route `blob`), not only streamed speech, so the slow-speech alerts see it. A request that produced no audio records no rate; a stream that fails part way keeps the rate of what it made. Voice cloning is not counted, because its time includes processing the reference recording.
