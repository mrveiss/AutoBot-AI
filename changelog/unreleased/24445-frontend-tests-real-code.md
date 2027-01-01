---
type: chore
scope: frontend
issue: 24445
---
Frontend unit tests that checked their own copy of the code now run the real components, store, config and registered service worker, and unused test helpers and dead mock handlers are gone.
