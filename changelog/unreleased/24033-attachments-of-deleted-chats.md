---
type: fix
scope: data-storage
issue: 24033
---
When an administrator deletes a chat, the files attached to it are deleted with it, as when its owner deletes it: their content is removed after an approval. Before, they stayed and nobody could delete them. A file that another chat uses as well stays available there, whoever deletes the first chat.
