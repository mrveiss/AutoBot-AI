---
type: fix
scope: frontend
issue: 23023
---
A failed request no longer shows users the HTTP log text ("HTTP 500: Internal Server Error", "HTTP 500: Unknown error"). `extractApiErrorMessage` and `extractErrorMessage` now show an HttpError's backend detail, or the caller's fallback when there is none. The fallbacks in the auto-research, code-evolution, sandbox file browser and embedding-switch views are now translated, and the embedding switch no longer shows a blank error. The notification fallback ("An error occurred", "… failed") is translated too.
