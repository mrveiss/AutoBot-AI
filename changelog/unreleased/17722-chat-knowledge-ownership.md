---
type: fix
scope: backend
issue: 17722
---
The chat-knowledge routes now act only on chats the signed-in user owns, has had shared with them, or administers; other chats answer as not found. Associating a file takes only a file of that chat in chat storage.
