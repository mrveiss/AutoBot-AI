---
type: fix
scope: memory
issue: 23904
---
Deleting a chat now removes the memory-graph entities that only that chat wrote, with their relations. An entity another chat or a person also wrote stays, without the reference to the deleted chat, and another owner's relations are left alone. Older extracted entities, which do not record every chat that wrote them, stay. The data-storage delete names kept entries in a `notice` field and still answers success. The live evaluation run also removes the graph entries of its own throwaway chats.
