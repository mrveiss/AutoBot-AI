---
type: fix
scope: backend
issue: 17722
---
The chat-knowledge routes now act only on chats the signed-in user owns, has had shared with them, or administers; other chats answer as not found. As on the conversation-file routes, organisation administrators no longer reach members' chats through these routes, and chats without a recorded owner are for administrators only. Associating a file takes only a file of that chat in chat storage, and a chat's context stays filed for the chat owner when someone it is shared with updates it. Listing the facts of a chat that has some works again, limited to the facts the caller may read.
