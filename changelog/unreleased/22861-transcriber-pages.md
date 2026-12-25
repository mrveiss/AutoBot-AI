---
type: feat
scope: frontend
issue: 22861
---
The transcriber pages offer export, adding to the knowledge base and speaker renaming, and use the shared components and translated text. A running recording shows its state as the server reports it, the player stays in reach on a long transcript, and a recording transcribed in the background after a voice turn is linked from the voice conversation. Hands-free voice listens again after a turn without a transcript.

Adding to the knowledge base no longer needs a collection: `collection_id` is optional on the push route. A link handed to the transcriber is downloaded into a media work directory, so a killed worker leaves nothing behind after the next start.
