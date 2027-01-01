---
type: refactor
scope: backend
issue: 18336
---
One resolver now decides the local ChromaDB folder: the configured path, else the data folder under the project root. A store already in use elsewhere stays where it is and is logged; nothing is moved.
