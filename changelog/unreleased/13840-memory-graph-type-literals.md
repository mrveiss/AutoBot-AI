---
type: fix
scope: backend
issue: 13840
---
Security memory-graph writes are no longer refused for an unknown entity type, and the orphan clean-up now deletes by id and needs a list of chats before it removes anything. Automatic entries for conversations, users, chat sessions, secrets and activity, and the memory graph initializer's `--migrate`, are off: these entries stay off until each is found by its exact id and is removed together with its chat, user or secret.
Entity extraction from conversations, and the memory graph task, are off for the same reason; the extraction page says so.
