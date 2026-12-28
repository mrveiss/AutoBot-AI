---
type: fix
scope: backend
issue: 23998
---
Saving an edited knowledge entry reports success. It answered an error before, although the edit was stored. A changed category is now stored too, also when it is the only change. The bulk category route and the knowledge import no longer answer an error after they stored the changes.
