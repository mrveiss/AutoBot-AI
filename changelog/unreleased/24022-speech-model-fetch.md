---
type: change
scope: voice
issue: 24022
---
The speech model used on AutoBot's own servers is fetched by install, update and container start only where recognition on this server is chosen, and loading it never fetches it. It can be downloaded on the SLM speech page, or brought to a host without internet with model_prefetch --speech.
