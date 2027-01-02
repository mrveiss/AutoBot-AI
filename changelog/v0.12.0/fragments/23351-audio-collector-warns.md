---
type: fix
scope: backend
issue: 23351
---
When the context-aware decision system's audio collector cannot reach the voice processing system, it now returns an explicit `audio_unavailable` context element that names the failure cause. It used to return an empty list, which looked like "no voice activity". The failure is logged at warning level once per cause until the voice system is reachable again; it used to be hidden at debug level.
