---
type: change
scope: voice
issue: 24187
---
Speech recognition has to be chosen: not configured, on AutoBot's own servers, or a named external provider. A new install starts not configured, and nothing is loaded, downloaded or sent until someone chooses. A chosen external provider that fails is no longer replaced by an engine on the server. The choice is changed on the SLM page only; one written earlier in the settings files is taken over at the first start.
