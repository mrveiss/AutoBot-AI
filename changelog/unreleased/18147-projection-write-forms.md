---
type: fix
scope: knowledge
issue: 18147
---
The knowledge base projection guard now also sees `setattr`, `__dict__`, tuple and list targets, and writes through a name bound to the app state. Startup no longer records `None` as the knowledge base in the status dict when the factory cannot provide one.
