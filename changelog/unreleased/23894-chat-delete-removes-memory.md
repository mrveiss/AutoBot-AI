---
type: fix
scope: memory
issue: 23894
---
Deleting a chat now deletes the word-for-word turns and the past questions saved from it, and the delete response says how many of each went. If either store cannot be cleared, the chat is kept and the delete can be repeated. Memory left by chats deleted earlier is not touched.

Redis calls of the saved memory that could never succeed now work (#23954): the optional word index, the cached memory summary and the Redis memory provider. Forgetting a saved turn also removes its words from that index, and reverting a fact drops cached answers built on the newer text.
