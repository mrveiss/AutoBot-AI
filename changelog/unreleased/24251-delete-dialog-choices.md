---
type: fix
scope: frontend
issue: 24251
---
The delete-chat dialog no longer offers "extract text", which had no effect. Only the facts ticked at the last confirm are kept, and the chat is not deleted while an unticked one is still marked as kept. Marks follow the same permission as the entry; when a ticked fact cannot be marked, for whatever reason, the chat is not deleted and the dialog says why. A refused mark, or an entry deleted elsewhere in the meantime, no longer blocks the delete once it is unticked.
