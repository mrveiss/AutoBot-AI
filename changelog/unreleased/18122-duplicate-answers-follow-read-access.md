---
type: fix
scope: security
issue: 18122
---
An existing fact now answers a new write as a duplicate only if the writer may read it; a system or connector write is answered only by a shared fact. Otherwise the writer's own copy is stored, and no answer names a fact the writer cannot read. A crawl reports how many pages it stored, found already stored, and could not store.
A chat-knowledge context now belongs to the signed-in user who creates it; the request no longer takes a user id.
