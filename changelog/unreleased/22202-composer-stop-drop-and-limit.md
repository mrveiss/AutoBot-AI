---
type: feat
scope: chat
issue: 22202
---
Files can be dropped on the message box, and a file that can't be attached is named in the list with the reason. While a reply streams, Send becomes Stop, Esc in the message box stops the reply, and the next message can already be written. A message that is too long is no longer cut: the counter shows by how much, and it can be sent once it is shorter. The message box takes its file size limit from the server (`AUTOBOT_CHAT_ATTACHMENT_MAX_FILE_BYTES`, 10 MB by default); the largest file a conversation stores is now a setting too, `AUTOBOT_CONVERSATION_FILE_MAX_BYTES`, 50 MB by default.
