---
type: fix
scope: files
issue: 24161
---
Copying a conversation file now creates a separate file, charged to the person who copies. A move keeps the original when it was edited after it was sent. Deleting a chat with its files to be transferred now transfers them first, and keeps the chat if any of them cannot be moved; transferring is for administrators. A file that arrives while its chat is being deleted is refused.
