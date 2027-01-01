---
type: refactor
scope: frontend
issue: 14822
---
The web client no longer carries an address for the removed `/api/ws` or for `/ws`: `liveEventsUrl` (`/api/ws/live`) is the one event socket URL, and the development server no longer proxies `/ws`.
