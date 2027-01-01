---
type: fix
scope: backend
issue: 24529
---
Combining several uploaded files works on the uploaded content. Media content given as text must be valid base64, otherwise the request is refused with a reason. An image or audio file that cannot be read, or audio outside the supported sample rate and length, is refused instead of being answered with an empty embedding; a failed embedding is an error. Audio embeddings accept the other supported audio formats, not only PCM WAV. Combining an image and an audio file answers with the fused result and its real confidence.
