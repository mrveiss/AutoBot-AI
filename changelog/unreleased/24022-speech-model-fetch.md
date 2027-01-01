---
type: feat
scope: voice
issue: 24022
---
No install, update or container start downloads a speech model any more, and loading one never fetches it. A model already on the host keeps working. Where recognition on AutoBot's own servers is chosen and the model is missing, the pages say so and link to the SLM speech page; a host without internet gets it with model_prefetch --speech.
