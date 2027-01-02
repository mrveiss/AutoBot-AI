---
type: fix
scope: frontend
issue: 11802
---
A failed or aborted voice-list fetch no longer shows the false "no speech voices installed" notice. useApiResource.refresh() now resolves with a typed outcome (completed, aborted, or failed), which useFetchEndpoint.load() and fetchVoices() pass through; the notice fires only after a completed fetch that returned zero voices.
