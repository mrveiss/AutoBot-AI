---
type: fixed
scope: knowledge
issue: 21945
---
An approved knowledge delete now holds the exclusive delete lease of the ChromaDB collection it empties, and a vector delete that fails or a lease that is refused is audited as a failure. Deleting a fact now removes its vector by id, which re-vectorizing also relies on, and bulk and collection deletes remove the durable fact row and the vector instead of only the Redis record.
